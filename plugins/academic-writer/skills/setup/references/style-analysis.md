# Writing Style Analysis Detail (Phase 2, Step 5 of 5, and the voice store)

> Read this when you reach "Step 5 of 5 — Writing Style" in SKILL.md. It has the full
> computational-extraction procedure and the qualitative-analysis steps, and hands the voice store
> over to the `voice` phase.

## Step 5 of 5 — Writing Style

(In `--quick` mode this step still runs, but only the narrative confirm/skip choice — the
computational extraction and the voice store step below are skipped in --quick mode.)

```python
AskUserQuestion(questions=[{
  "question": "To write articles that sound like you, I need to analyze your past work. Have you added papers to the past-articles/ folder?",
  "header": "Style (5/5)",
  "options": [
    {
      "label": "Yes, my papers are ready",
      "description": "Analyze them now to extract your writing fingerprint.",
      "markdown": "```\nStyle Analysis\n──────────────\n→ Reads PDF and DOCX files in past-articles/\n→ Analyzes 25 style dimensions:\n   sentence length, structure, vocabulary,\n   paragraph patterns, transitions, citations,\n   rhetorical moves, tone, intro/conclusion style\n→ Shows you the fingerprint before saving\n→ You can correct anything before it's stored\n```"
    },
    {
      "label": "Skip for now",
      "description": "Profile will be saved without a style fingerprint. Articles will use generic academic style.",
      "markdown": "```\nSkip Style Analysis\n───────────────────\n⚠ Articles won't match your voice yet\n→ Add papers to past-articles/ anytime\n→ Re-run: /academic-writer:setup init\n   (choose 'Update' → 'Style Analysis')\n```"
    }
  ],
  "multiSelect": false
}])
```

**If "Yes, my papers are ready"**, run:

```bash
ls past-articles/
```

**(skipped in --quick mode)** The Computational extraction step and the voice store
step below do not run in `--quick` mode. In quick mode, do only a lightweight narrative pass:
read a couple of files and describe style qualitatively (categories D, F, G below), then save that
narrative under `## Style Fingerprint` in Phase 4 as free text instead of the full JSON object.

**Step 1: Computational extraction** — Run the metrics extraction script to get hard numbers.

The numbers describe this researcher only. Do not compare them with a "norm for Hebrew": the
baseline figures in the *Hebrew Linguistic Reference* are illustrative examples, never measured on
a corpus, so the extractor's `--contrastive` comparison is switched off.

**Skip this download.** It is kept only for the day a measured baseline exists; today nothing reads
the file:

```bash
mkdir -p .ctx
BASELINE_TITLE="Hebrew Linguistic Reference"
BASELINE_ID=$(trove items list --json 2>/dev/null | jq -r --arg t "$BASELINE_TITLE" '[(if type == "object" then .items else . end)[] | select(.title == $t)] | if length == 1 then .[0].id elif length > 1 then (sort_by(.id) | .[0].id) else empty end')
if [ -n "$BASELINE_ID" ]; then
  if trove items get "$BASELINE_ID" > .ctx/hebrew-linguistic-reference.md.tmp && [ -s .ctx/hebrew-linguistic-reference.md.tmp ]; then
    mv .ctx/hebrew-linguistic-reference.md.tmp .ctx/hebrew-linguistic-reference.md
  else
    rm -f .ctx/hebrew-linguistic-reference.md.tmp
    echo "Found '$BASELINE_TITLE' but could not download it — continuing without a contrastive baseline (non-fatal)."
  fi
else
  echo "Could not find Trove item titled '$BASELINE_TITLE' by exact title match — continuing without a contrastive baseline (non-fatal)."
  echo "If you want contrastive scoring, search Trove manually (trove items list --json | jq) and rename the item to match exactly, or re-run init after adding it."
fi
```

Run the extractor:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/extract-style-metrics.py" \
  --input past-articles/ \
  --aggregate \
  --json \
  --output /tmp/style-metrics.json
```

Read the results:
```bash
cat /tmp/style-metrics.json
```

This gives you 30+ numerical metrics (sentence length, passive voice, transitions, etc.). It also includes a `frequentTerms` field — the researcher's own top-N high-frequency content vocabulary (count/length controlled by `thresholds.json > typography.styleMetrics.topFrequentTermsCount` / `minTermLength`). Keep `frequentTerms` in the fingerprint object as-is when you assemble the `## Style Fingerprint` JSON block in Phase 4 below — it steers the section-writer toward the researcher's own established terminology instead of generic phrasing (see `style-fingerprint-rubric.md § Preferred Terminology`).

**Step 2: Text extraction for qualitative analysis** — For each file, extract text mechanically:
- PDF: `sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" -c "import sys; import pdfplumber; [print(p.extract_text()) for p in pdfplumber.open(sys.argv[1]).pages]" past-articles/FILENAME`. **If this fails** (pdfplumber not installed, or extraction errors), do NOT fall back to a crude `strings`-style byte extraction — it produces garbled, unreliable text. Instead skip that file for the qualitative pass, note it as skipped, and continue with the rest of the corpus.
- DOCX: `sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" -c "import docx; d=docx.Document('past-articles/FILENAME'); [print(p.text) for p in d.paragraphs]" 2>/dev/null`

**Step 3: Qualitative analysis** — Read the text and computational metrics. Analyze across the qualitative dimensions (C–I below) that the script cannot compute: paragraph formula, tone, rhetorical patterns, templates, representative excerpts.

Show the combined fingerprint summary (computational + qualitative) and confirm before saving:

```python
AskUserQuestion(questions=[{
  "question": "Here's the writing fingerprint I extracted. Is this accurate?",
  "header": "Style check",
  "options": [
    {"label": "Looks good — save it", "description": "Profile will be saved with this fingerprint."},
    {"label": "I'd like to adjust some things", "description": "Tell me what to change and I'll update before saving."}
  ],
  "multiSelect": false
}])
```

### 25-Dimension Style Analysis

Full rubric (all 30 dimensions across 8 categories A–I): see `references/profile-schema.md`.

## Voice store

**(skipped in --quick mode)**

This step saves the style fingerprint in the profile only. The voice store that drafts are written from is built by the `voice` phase: read `${CLAUDE_SKILL_DIR}/phases/voice.md` when `init` reaches it, or later through `/academic-writer:setup voice`. The author can start writing without it.
