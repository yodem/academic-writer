# Write completion steps

W5 (`aw synthesize`) has saved its paragraph-level transition edits by the time you reach this
reference; the drafts are unchanged. Step 9c turns them into suggestions on the Word file. After
drafting, never change the article's text yourself: every change is a suggestion with a reason.

### Step 8.5: Abstract Generation


Generate a structured abstract (תקציר) from the completed article. The abstract has 3 parts:

1. **Topic & research question** — What is this article about? What question does it address?
2. **Methodology & sources** — What approach was used? Which sources were analyzed?
3. **Main findings & contribution** — What did the research find? How does it advance the field?

**Length:** 150–300 words in `targetLanguage`.

**Dual-language abstracts:** Check the profile for `abstractLanguages`. If it includes languages beyond `targetLanguage` (e.g., both Hebrew and English), generate an abstract in each language.

If `abstractLanguages` is not set in the profile, default to `[targetLanguage]` only.

Store the abstract(s) for inclusion in the DOCX output.

---

### Step 8.7: Self-Review (Quality Gate)


Run the self-review checklist from `/academic-writer:write review`. Score the article on 6 dimensions (each 1–10):

1. **Structure** — Intro/conclusion conventions, logical section order
2. **Argument Logic** — Each section advances thesis, no gaps
3. **Citation Completeness** — Every claim cited, consistent format
4. **Source Coverage** — All sources used, balanced distribution
5. **Writing Quality** — Matches style fingerprint, no grammar issues
6. **Academic Conventions** — Linking word variety, paragraph length, transitions

Present the scorecard to the researcher. This step only scores; no reviewer agent is started.

**If score is below the self-review threshold defined in `thresholds.json` (default 40/60)**, ask whether to proceed or address issues first (using `AskUserQuestion`).
**If score meets or exceeds the threshold (default 40/60)**, show the scorecard and continue to DOCX output.

---

### Step 9: DOCX Output


Assemble the final article and write to both Markdown and DOCX:

```bash
# Output to project's articles/ directory (created if needed)
mkdir -p articles
FILEBASE="$(echo 'SUBJECT' | tr ' ' '-' | tr '[:upper:]' '[:lower:]' | head -c 50)"
MD_PATH="articles/${FILEBASE}.md"
DOCX_PATH="articles/${FILEBASE}.docx"
```

#### Step 9a: Markdown Output

Assemble the article from `.academic-helper/drafts/<unitId>.md` (intro first, then body units in
outline order, then conclusion — these are the same files W4's audit and W5's synthesis already
finalized; do not re-draft, paraphrase or correct them here). Use the `Write` tool to write the assembled
result as markdown to `$MD_PATH` — title as H1, thesis as an italic line below it, section headings
as H2 (only when `totalWords > 1500`), inline citations kept exactly as they appear. Exact structure
template and full rules: see `references/docx-generation.md#step-9a-markdown-output`.

#### Step 9a.5: Hebrew Punctuation Validation (mandatory quality gate)

Before generating the DOCX, run the deterministic punctuation validator over the markdown file just written:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/validate-hebrew-punctuation.py" "$MD_PATH"
```

This checks logical bracket/paren/quote balance and flags mixed gershayim/straight-quote characters and likely-missing bidi marks around embedded Latin/digit runs — the exact class of defect that causes mismatched parentheses and quotation marks in the rendered DOCX.

- **If the script exits non-zero**, review each reported violation. Change neither the markdown nor a draft: Step 9c runs the same check on the Word file and turns each finding into a suggestion or a comment with its reason. Where the right correction is clear and code cannot make it (for example a missing bracket), add it to `.academic-helper/runs/<run-id>/fixes.json` as `[{"quote": "words copied exactly, without footnote markers", "replacement": "the corrected words", "reason": "one plain sentence"}]`, for Step 9c.
- **Either way**, continue.

This gate is mandatory for any article containing Hebrew text — it is not optional and must not be skipped even under time pressure.

#### Step 9a.6: Citation Floor (mandatory quality gate)

The per-paragraph auditor is a **presence** check — it verifies that claims which *are* cited are cited correctly. It is structurally blind to a paragraph that cites nothing, and the self-review scorecard's 1–10 "Citation Completeness" dimension cannot separate 15 footnotes from 30. Absence needs its own counting gate (`VER-18`), and the count is arithmetic, not judgement.

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/gate.py" citation-floor "$MD_PATH" \
  --sources .academic-helper/sources.json --drafts .academic-helper/drafts --json
```

Only **secondary** citations count toward the floor: primary sources are quoted inline in this field, so a raw citation count reads healthy on an article carrying almost no scholarly engagement. Floors live in `thresholds.json > citationFloor` — never hardcode them here.

- **Exit 1** — the article is under a floor. Do not ship it. Either the argument genuinely lacks scholarly engagement (send the thin units back through W4 with the gate's per-unit counts, `units` in its output, as a redraft feedback file), or the drafts cite too little.
- **Exit 2** — the gate could not run (neither `sources.json` nor `evidence.json`, or an article or draft that is not readable UTF-8 text). Fix the cause; an unrun gate is not a passed gate.
- **Exit 0** — continue to Step 9b.

#### Step 9a.7: Cited works

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/gate.py" cited-works "$MD_PATH" \
  --sources .academic-helper/sources.json --json
```

Add `--references <file>` when the author has a reference list of their own (plain text or markdown, one entry per line). This is a report, not a block: exit 1 means there is something to tell the author, exit 2 that it could not run (say so; a reference list must be UTF-8 text, not a Word file). If `status` is `no-citation-recognised`, nothing was checked: tell the author that the check recognised no citation in the article, so it says nothing about the works or their list, and have them check both by hand. Otherwise give them in the closing report `works` with each one's `missing` fields, the `unresolved` citations, the `ambiguous` ones with their candidate works, and with a list `citedNotListed`, `listedNotCited` and `listUnchecked` (entries that an unresolved or ambiguous citation may mean). The check can miss citations written in other forms, so present `listedNotCited` as entries it found no citation of, to be checked before removing any. Never fill in a missing field from memory and never add it to the article. Matching is by title and author name, so an entry written very differently may appear in both lists.

#### Step 9a.8: AI-use facts

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/activity.py" facts .academic-helper/runs/<run-id>
```

Show the author these facts in plain words: which steps ran, which model drafted which step, how many paragraphs passed or failed the citation audit, and what the record does not hold (`notRecorded`). Add what you yourself did in this session (outline, abstract, corrections). When this article is for a course, add the course's recorded rule (`courses.py ai-rule <slug>`). Give facts only: the author words and makes the declaration, and you never write that a rule was followed. If they give their wording now, put it in the cover file as `aiUseDeclaration`; otherwise a cover page carries one general sentence, which they should edit. If the command fails, say that there is no run record.

#### Step 9b: DOCX Output

Call `aw docx` to read the draft units in outline order, structure `[^KEY]` markers as Word
footnotes, and generate the article JSON in the run directory. Keep the abstract and self-review
steps above. Pass optional JSON files for cover page, abstract, or format when populated.

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" docx \
  --outline "$PWD/.academic-helper/outline.json" --run <run-id> --out "$DOCX_PATH" \
  --title "ARTICLE_TITLE" --cover-file "$COVER_JSON" --abstract-file "$ABSTRACT_JSON" --format-file "$FORMAT_JSON"
```

The script handles all RTL formatting, directional marks, citation parentheses splitting, and conditional section titles deterministically. An existing Word file is never written over: the `docx` field of the output is the file that was made.

#### Step 9c: Suggestions and comments on the Word file (mandatory)

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" suggest finish \
  --article "<the docx field from Step 9b>" --run <run-id>
```

Add `--fixes "$PWD/.academic-helper/runs/<run-id>/fixes.json"` when Step 9a.5 wrote one. It writes a review copy with the synthesis edits and punctuation fixes as tracked suggestions and the citation notes as comments, and prints `{"word", "wrote", "suggestions", "comments", "notApplied"}`. Tell the author to open the file named in `word`. Tell them about every entry of `notApplied` in plain words: what was meant and why it is not in the file. Exit 3 means the Word file is open: ask them to save and close it, then run the command again. `"choose": true` means the file named is not the latest one of its review: ask the author which one holds ("The latest file of the review" / "The file I named") and run it again with `--take current` or `--take given`.

Log output completion:

**Close the run in the gate ledger.** Until this runs, the `gate-enforce` Stop hook treats the run
as still in flight and will keep blocking the end of the turn:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" - <<'PY'
import json, pathlib
p = pathlib.Path('.academic-helper/session-state.json')
if p.exists():
    d = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(d.get('run'), dict):
        d['run']['completed'] = True
        p.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
PY
```

Report completion to the researcher — word count, citation count, section count, language, and a
per-check summary of quality-gate outcomes. Exact template: see
`references/docx-generation.md#closing-report-template`. Then tell them that `/academic-writer:write review` puts the reviewers' comments and suggestions into the Word file.
