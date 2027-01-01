# Academic Writer — Edit Section

Revise one focused section. For changes across the whole article, hand off to `/academic-writer:write edit`.

0. Choose the run ID for this edit now (the run ID rule is below, under the edit step). Then record the run before anything else:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$PWD" --data-dir "${CLAUDE_PLUGIN_DATA}" activity start --flow edit-section --run-id <run-id>
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/home.py" --data-dir "${CLAUDE_PLUGIN_DATA}" register --path "$PWD" --type project
```

`activity start` writes its opening line once per run, so it is safe to repeat. If `home.py register` says no home folder is set, skip it and tell the researcher once.

1. Read the section the author chose. If it is unclear which one, list the article's headings and ask.
2. If the author gave no instruction, ask what they want: rewrite, expand, shorten, fix a citation, or change the style.
3. Write the instruction to a temporary file inside the project. Then see whether the article has a Word file, which is the article once it exists:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" suggest text \
  --article <article> --out .academic-helper/runs/<run-id>/edit-old.md --section "<the section's heading>"
```

`"word"` names a file: use `edit-old.md`, unchanged, as `<section-file>` (with no heading in the Word file, use `--range <from>-<to>` instead of `--section`). `"word"` is null: write the section to `<section-file>` yourself. `"choose": true`: the file the author named is not the latest one of the review. Ask with AskUserQuestion which one holds, naming both ("The latest file of the review" / "The file I named"), and run the same command again with `--take current` or `--take given`. Never choose for them; when `currentIsThere` is false the latest file has to be put back in its place before it can be used. Exit 3 means the Word file is open: ask the author to save and close it. Then run:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" edit \
  --text-file <section-file> --instruction-file <instruction-file> --lang <he|en> --run <run-id> --out <output-file>
```

- Choose one run ID for this edit, e.g. `edit-ashkenazi-creation-20261015-1430` (a short English label, then the date and time). Use only Latin letters, digits and hyphens: transliterate a Hebrew title or use a short English label, because the library refuses any other character in an id. Use the same `<run-id>` for the auditor.
- For a short instruction you may use `--instruction <text>` instead.
- Take `--lang` from `.academic-helper/profile.md`, or ask the author.

4. Read the returned `revised_text`, `facts` and the output file. `facts` is a comparison by code of the numbers, Hebrew-letter years, quotations and citation marks of the old and new text; tell the author every difference it lists. Without a Word file, show the author the before/after before applying it. With one, change nothing yourself: step 7 makes the suggestions.
5. Keep the section's citations unless the author asked to change them. **Always when `facts.changed` is true**, and also when it is false but the meaning of a claim changed (the code does not see a dropped "not"), send every paragraph of the section to the `auditor` agent in one batched call, with `runId: <run-id>` (the `--run` value used for `aw edit`) in the prompt: the auditor is the only gate that checks citations against the real sources.
6. Correct and re-audit any FAIL or PARTIAL paragraph. When the answer is not readable JSON or leaves out a paragraph, run the same audit again, once, without changing the text; a paragraph that still has no verdict was not checked, so say so and do not accept it. Without a Word file, replace the accepted text only with PASS paragraphs and their `taggedText`.
7. With a Word file, save the auditor's answer (if there was one) exactly as returned to `.academic-helper/runs/<run-id>/audit-edit.json`, with `PARAGRAPH_INDEX` counting the paragraphs of `<output-file>` from 0 (footnote definition lines are not paragraphs), and run:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" suggest compare \
  --article <article> --old .academic-helper/runs/<run-id>/edit-old.md --new <output-file> --instruction-file <instruction-file>
```

Add `--audit <that file>` when there was an audit. Tell the author to open the file named in `word`, where each change is a suggestion with the instruction as its reason, and tell them every entry of `notApplied`.

Finally, end the run: `"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$PWD" --data-dir "${CLAUDE_PLUGIN_DATA}" activity end --run-id <run-id> --exit OK`. If the edit or the auditor check failed and you stop, use `--exit ERROR` instead. Ending a run that `aw edit` already ended is a no-op.

