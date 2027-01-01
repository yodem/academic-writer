# Voice store

Run the `aw voice` commands that manage the author's shared voice store in `${CLAUDE_PLUGIN_DATA}/voice`. Every draft is written to sound like this store, so the author approves what goes into it. Always pass both `--data-dir` and `--project-dir`: Bash does not receive Claude's plugin variables as environment variables, so the command cannot find them on its own.

Explain each step to the author in one plain sentence before you run it.

## Migrate

Run `aw --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" voice migrate --from "$PWD"`. It reads any existing `AUTHOR_VOICE.md`, `.voice/fingerprint.md` and `.academic-helper/voice-exemplars.md` and creates the versioned store. Review the result with the author before continuing.

## Choose exemplars

Run `aw --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" voice exemplars --corpus "$PWD/past-articles"`. If `past-articles/` is missing or empty, stop and ask the author to copy 3 or more of their published articles (.docx, .pdf, .md or .txt) into a `past-articles` folder inside this project, then run this command again. Show each candidate paragraph with its source paper. Ask the author to pick the number of finished-paper paragraphs set in `thresholds.json > voice.selection` (12 to 20 by default). Save only the chosen ones as JSONL records in `voice/exemplars.jsonl`, each with a stable id, the source paper name and the text. Ask before replacing earlier selections.

## Derive moves

Skip this when the voice comes from a voice book: its rules are written there.

Run `aw --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" voice moves --run-id "voice-moves"`. This makes one Gemini call and writes `rules.md`, a short list of the author's characteristic writing moves. Go through the rules with the author and adjust any they do not recognise. The maximum number of lines is set in `thresholds.json > voice.bundle.maxRuleLines`.

## The voice book (only with Trove)

Skip this section unless the profile has Trove enabled (`tools.trove.enabled: true`, or `tools.candlekeep.enabled` in older profiles); without it, the store in the plugin data folder is the only copy, and uninstalling the plugin without `--keep-data` deletes it — say so once.

With Trove, the author has one voice for everything they write: a Trove book of plain pages, titled `Voice Store — <author_key>`. One page holds the ground that all their writing shares, and each kind of writing (academic prose, posts, books) has a page with only what differs. The page of a kind wins over the ground. **Only the `trove:book-writer` agent writes this book, and the plugin only reads it.**

- **Read it:** `aw … voice pull`, through the wrapper that passes both paths: `bash "${CLAUDE_PLUGIN_ROOT}/skills/setup/voice-sync.sh" pull "${CLAUDE_PLUGIN_DATA}" "$PWD"`. It takes the pages "Voice · Shared ground", "Voice · Academic prose", "Voice · Words", "Voice · Passages: academic prose" and "Voice · Corrections". When a page cannot be read, it names the line and keeps the last good copy. Report such an error as an error.
- **Make it, when there is none or Trove still holds the old JSON store** (the pull says so): run `aw --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" voice book`. It prints the path of a draft with these pages, filled from the local store. Go through it with the author, page by page: take out what they do not recognise and every number that nobody measured. Then start the `trove:book-writer` agent with the draft: a new book, or the whole text of the book with that title.
- **Change it:** agree the exact text with the author, then give the agent the book, the page title and the text. A rule moves to "Voice · Shared ground" only when two kinds of writing show it.
- **File corrections:** `aw --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" voice unfiled` prints the author's corrections that wait on this computer. Give each one a heading that says what it shows, ask the author, and hand them to the agent for the page "Voice · Corrections". Then pull; the ones that the book holds stop waiting.
- Never copy the store into `$HOME` or into another project; the store belongs to this author's plugin data only.
