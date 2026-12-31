# Learn from new articles

Keep the author's voice store current. Show every proposed change before saving it: the voice store shapes every future draft, so the author must recognise what goes into it.

## 1. Find new papers

Compare the files in `past-articles/` with the `analyzedArticles` list in `.academic-helper/profile.md`. For each new paper, run `sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/extract-style-metrics.py"` and show the author how the style metrics differ from the current fingerprint before you update it.

With a voice book in Trove (the last pull said so, or `.sync.json` in the `voice` folder has `"form": "book"`), what the author chooses in the next steps goes to the `trove:book-writer` agent as text for the named page, and not into the local files: paragraphs to "Voice · Passages: academic prose", words to "Voice · Words". See the section on the voice book in [voice.md](voice.md).

## 2. Refresh exemplar paragraphs

Run:

```bash
aw --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" voice exemplars --corpus "$PWD/past-articles"
```

Show each candidate paragraph with the paper it came from. Ask the author to choose the number of paragraphs set in `thresholds.json > voice.selection`, taken from finished papers only. Save the chosen ones to `${CLAUDE_PLUGIN_DATA}/voice/exemplars.jsonl` with a stable id, the source paper name and the text. Never replace an exemplar the author selected earlier without asking.

## 3. Record the author's rewrites

Save each author rewrite as a `{before, after}` row in `pairs.jsonl`. When the same preference shows up repeatedly, propose a summary for `style-words.json`, show it, and save it only after the author agrees.

## 4. Bring it together

With a voice book, have the agent file what waits (`aw … voice unfiled`), then pull it again:

```bash
bash "${CLAUDE_PLUGIN_ROOT}/skills/setup/voice-sync.sh" pull "${CLAUDE_PLUGIN_DATA}" "$PWD"
```

Report any error as an error. Without Trove nothing more is needed: the local files are the store.
