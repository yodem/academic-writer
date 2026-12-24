# Proofread an article

Proofreading never edits the source article, so the author always keeps their original. There are two ways, by what the author should get:

- **A Word file with suggestions and comments** (the article is a `.docx`, it already has a Word file or a review, or the author asked for tracked changes): use the review path with the proofreader alone. Read `${CLAUDE_SKILL_DIR}/phases/review.md` and do "Review the article" with `--only proofread` (with `--gemini-only` only when the author wrote it). This needs an agent, so run it in the conversation, not as a subagent. Skip the rest of this file.
- **A corrected Markdown copy with a report** (a `.md` or `.txt` article with no Word file, or a Word file the author wants only as Markdown): `aw proofread`, below.

## Run

Record the run first, with the same run id the command below uses, and register the workspace. This runs on every path that uses `aw proofread`, including a Word file:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$CLAUDE_PROJECT_DIR" --data-dir "${CLAUDE_PLUGIN_DATA}" activity start --flow proofread --run-id "proofread-<run-id>"
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/home.py" --data-dir "${CLAUDE_PLUGIN_DATA}" register --path "$CLAUDE_PROJECT_DIR" --type project
```

If `home.py register` says no home folder is set, skip it and tell the researcher once.

For a Markdown article, run the plugin command with a run id and an output folder. Always pass the plugin data directory and the project directory. `aw proofread` records its own `find`, `verify`, `memo` and `apply` steps and ends the run:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" proofread "path/to/article.md" \
  --run "proofread-<run-id>" --out "proofread-output" \
  --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$CLAUDE_PROJECT_DIR"
```

- Add `--venue <slug>` when the author names a journal or venue. The project's `.academic-helper/venues/<slug>.md` is used when it exists; otherwise a venue bundled with the plugin is used. The one bundled profile is `bar-ilan-seminar-apa-he` (hybrid citation style for a Hebrew seminar paper); use it only when the author asks for that style.
- Add `--only mechanical`, `--only language` or `--only editorial` when the author wants just one pass (mechanical = typos and punctuation; language = wording and grammar; editorial = the memo on clarity and flow).
- Do not read or print the article into the conversation. The command writes the detailed results to the output folder; copying the article here would only cost time and tokens.

The command validates its list of changes before applying them. The same check can be run on its own:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/gate.py" changes-schema "proofread-output/changes.json" --json
```

For a Word document that should end as Markdown, convert it with `pandoc` first and run `aw proofread` on that Markdown.

Check for pandoc first with `command -v pandoc`. If the prompt that started this phase says `Pandoc: installed`, the author already agreed and pandoc was installed: do not ask anything. When this phase runs as a subagent (it cannot ask the author) and pandoc is still missing, stop and return exactly `NEEDS INPUT: Install pandoc now?` and nothing else. Otherwise, if it is missing, explain in one sentence that pandoc is a free converter that reads Word files, then ask with AskUserQuestion ("Install pandoc now?" — "Yes, install it" / "Skip — I'll give you a .md or .txt file instead"). Only on yes, install it: macOS `brew install pandoc` (needs Homebrew; if `brew` is missing, give the researcher the download link https://pandoc.org/installing.html instead), Windows `winget install --id JohnMacFarlane.Pandoc -e`, Linux `sudo apt install pandoc`. Report the result in plain words.

```bash
pandoc "path/to/article.docx" -t markdown -o "proofread-output/article.md"
```

## Show the result

Show the short JSON summary that `aw proofread` prints, then links to `proofed.md`, `report.md` and `memo.md` in the output folder. Remind the author the original is untouched. Explain that suggestions the checker rejected ("refuted") are still listed in `changes.json` and the report, so the author can review them too.

If the `pandoc` step fails, end the run as failed: `"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$CLAUDE_PROJECT_DIR" --data-dir "${CLAUDE_PLUGIN_DATA}" activity end --run-id "proofread-<run-id>" --exit ERROR`. After a successful run, `aw proofread` has already ended it, so no call is needed.
