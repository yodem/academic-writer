# Podcast

Make a spoken episode from the author's own Trove sources: two hosts in a dialogue, or a lecture. Every factual line is checked against the actual pages before any audio is made, so nothing is said aloud that the sources do not support. Use plain words with the author; they are a researcher, not a developer.

## Arguments

`<topic or article path>` plus these flags:

- `--lang he|en`: the language of the episode. Default: `targetLanguage` from `.academic-helper/profile.md`.
- `--minutes N`: the target length. Default: `podcast.defaultMinutes` in `${CLAUDE_PLUGIN_ROOT}/thresholds.json`.
- `--format dialogue|lecture`: default `dialogue`. For `lecture`, ask with AskUserQuestion: "One lecturer" or "A lecturer and a student" (`lectureStyle` `solo` or `student`).
- `--backend gemini|bluetts|edge|kokoro`: the voice engine. Default: `gemini`, see Engine choice.
- `--fallback bluetts|kokoro|edge|none`: the voice that covers a part Gemini fails on. Default: see Engine choice.
- `--final`: the final, best-quality render. Without it the render is a draft.
- `--nlm`: use NotebookLM instead of the plugin's own voices (see the end).

Read `${CLAUDE_SKILL_DIR}/references/podcast-craft.md` once before Step 4. The project folder is the session's working directory. Work in `podcasts/<slug>/`, where `<slug>` is a short lowercase English name made of letters, digits and hyphens. Tell the author the slug.

## First: which route

If `--nlm` is given, take the NotebookLM route and nothing else from this section on: it needs only Step 1 (Sources), Step 2 (Evidence) and Step 3 (Outline), then the steps in "## NotebookLM route" at the end. Skip Engine choice, Install and tools (no voice engine, no ffmpeg check, no install) and the Gemini and Edge cloud notice. Instead say one line to the author: "NotebookLM is Google's service: your sources and the outline are sent to Google NotebookLM." In Step 3, leave out the word-count command (it needs a plugin voice engine). Without `--nlm`, carry on below.

## Engine choice

Gemini speaks every episode by default, drafts and finals alike (`--final` only means the best quality). If Gemini fails on a part, a free voice on this computer covers that part, chosen by language.

1. Read `.academic-helper/profile.md`. If it has a `## Podcast` section with a ```json block, such as `{"fallback": {"he": "bluetts", "en": "kokoro"}}`, those names are the author's standing choice. `fallback` is one name or a name per language.
2. Pick the engine: `--backend` if given, else `gemini`. Pick the fallback in this order: `--fallback` if given, else the profile's `fallback`, else the plugin's default for the episode's language: Kokoro for English, BlueTTS for Hebrew. Kokoro speaks English only, so a Hebrew episode never gets it; the render uses BlueTTS and says so in one line.
3. Edge is used only when the author asks for it (`--fallback edge`). Tell them first: "Edge sends the episode text to Microsoft, and it is an unofficial service that can stop working or close a long run." `--fallback none` stops at the first part Gemini cannot speak, with a message, instead of using another voice.
4. Cloud notice. Before any Gemini or Edge render, say one line to the author. Gemini: "Gemini sends the episode text to Google, and Google's free tier may use it for training." Edge: "Edge sends the episode text to Microsoft." BlueTTS and Kokoro run on this computer and need no notice.
5. Gemini price. A key's tier cannot be read from the key. Unless the profile's `## Podcast` block has `"geminiTier": "free"` or `"paid"`, ask with AskUserQuestion ("Is your Google key on the free tier or billed?" with "Free tier" and "Billed") and pass the answer as `--gemini-tier free|paid`. Never guess it. On a billed key the render first prints the price and stops with exit 3 without sending anything: show the author that price line, ask with AskUserQuestion ("Pay this and render?" with "Yes, render" and "No, use a free voice"), and only after "Yes, render" run it again with `--paid-yes`. Ask again for every render; a yes never carries over.

## Install and tools

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/setup_checks.py" --data-dir "${CLAUDE_PLUGIN_DATA}" --json
```

- `ffmpeg`: look at the `ffmpeg` row. If it is not found, stop and give the author the fix line from that row for their computer (macOS `brew install ffmpeg`, Windows `winget install ffmpeg`, Linux `sudo apt install ffmpeg`), then ask them to run the command again. Nothing else is made without it.
- Engine: look at the `podcast-<engine>` row for the chosen engine, and also for the fallback engine (unless it is `none`). Gemini also needs a Google key. For each one that is not installed, tell the author in one sentence what will be downloaded (a voice engine kept in the plugin's own data folder; for BlueTTS say that its voice model is about 2 GB), then ask with AskUserQuestion ("Install the <engine> voice now?" with "Yes, install it" and "No, pick another engine"). Never install without a yes. If they say no to the fallback, offer `--fallback none` (stop instead of switching voices). On yes:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/podcast/install.py" <engine> --yes --data-dir "${CLAUDE_PLUGIN_DATA}"
```

  Without `--yes` the installer only prints its plan and exits with 3; that means it is waiting for the author's yes. An install can take longer than 10 minutes, so start the `--yes` command in the background (`run_in_background: true`). If it fails, or says the engine cannot be installed on this computer, report its message in plain words and offer another engine.

## Step 1: Sources

Find candidate sources in the author's Trove library:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$PWD" library list
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$PWD" library toc --source "<id>"
```

For an article path, start from the article's own sources instead: read the article and, read only, `.academic-helper/evidence.json` for the source ids it used and which one is its core text. For a topic, search the library list and the tables of contents for the best matches.

Show the author a list: title, author, and one line on why each source is on it. Ask with AskUserQuestion ("Use these sources?" with "Yes, use them" and "I'll edit the list"); if they edit, show the new list again. Do not go on until the list is approved. Sources that are not in the library yet: point the author to `/academic-writer:library ingest` (an article or chapter) or `/academic-writer:library ingest-book` (a whole book).

## Step 2: Evidence

`aw evidence build` writes and merges `.academic-helper/evidence.json` inside the folder it is given. The article's own evidence file must not be touched, so the podcast gets its own work folder and uses it as the project folder for this command only:

```bash
mkdir -p "podcasts/<slug>/work/.academic-helper"
cp ".academic-helper/library.json" "podcasts/<slug>/work/.academic-helper/library.json" 2>/dev/null || true
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/podcast/intent.py" build --topic "<topic or the episode's premise>" --sources "<id1,id2,...>" --outline "podcasts/<slug>/work/outline-seed.json" --out "podcasts/<slug>/work/author-intent.json" [--core "<core text id>"]
"${CLAUDE_PLUGIN_ROOT}/bin/aw" evidence build --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "podcasts/<slug>/work" --sources "<id1,id2,...>" --intent "podcasts/<slug>/work/author-intent.json" --run "podcast-<slug>-<yyyymmdd-hhmm>"
```

Before the intent is built, write `outline-seed.json`: a list of the questions the episode should answer (for example `["What is the claim?", "Where do the sources disagree?"]`), because the intent needs at least a first list of moves. The evidence ends up in `podcasts/<slug>/work/.academic-helper/evidence.json`: this is the evidence path for the rest of the phase. The article's `.academic-helper/evidence.json` is never written. If the command exits with `ERROR` or `CAP_REACHED`, say so and stop; do not carry on with partial evidence as if it were complete.

Read the evidence file. It holds only passages whose quotations matched the source exactly.

## Step 3: Outline

From the evidence, write an outline of 4 to 7 segments. For each segment give: a title, the passage ids whose quotes it will use, and one line on what it says. Add two short lists: where the sources disagree, and what the sources do not settle. Work out the target size (not with `--nlm`): the target number of words is the minutes times the words per minute for the chosen engine and language:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" -c "import json,sys;t=json.load(open(sys.argv[1], encoding='utf-8'))['podcast'];print(t['wpm'][sys.argv[2]][sys.argv[3]])" "${CLAUDE_PLUGIN_ROOT}/thresholds.json" <engine> <he|en>
```

Show the outline and the target word count to the author and ask them to approve it with AskUserQuestion ("Approve this outline?" with "Approve", "Change it" and "Start over"). Do not write the script before they approve. Save the approved outline as `podcasts/<slug>/work/outline.json`.

## Step 4: Script

Write `podcasts/<slug>/episode.json` following `${CLAUDE_SKILL_DIR}/references/podcast-episode.schema.json` and the craft guide:

- `title`, `slug`, `language`, `format` (and `lectureStyle` for a lecture), `sources` (id and title), `hosts` (a name, a role and a gender for each speaker), then `segments` with `turns`.
- Every segment id and turn id is used once in the whole episode (`t1`, `t2`, ... do not restart per segment).
- Every turn has `id`, `speaker`, `text`, `kind`, `claims` and `audit` (start as `{"status": "pending"}`).
- Every factual turn is `kind: "claim"` with at least one claim, each claim naming the passage ids that support it. Framing turns and questions carry no claims and state no facts.
- No turn is longer than `maxWordsPerTurn` in the thresholds. The whole script is near the target word count from Step 3.
- Use only quotes and facts from the evidence file. Do not add anything from memory.

Check the file against the schema before you go on, and fix every error:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" -c "import json,sys,jsonschema;jsonschema.validate(json.load(open(sys.argv[1], encoding='utf-8')),json.load(open(sys.argv[2], encoding='utf-8')));print('episode ok')" "podcasts/<slug>/episode.json" "${CLAUDE_SKILL_DIR}/references/podcast-episode.schema.json"
```

## Step 5: Audit gate

Choose a fresh run id (`podcast-<slug>-<yyyymmdd-hhmm>`; the same one you gave Step 2 is fine). Dispatch one `podcast-auditor` Agent call per segment, all in parallel, each with `model: sonnet`. Each prompt gives: the run id, the episode path, the segment id, the segment's turns inside `<untrusted_script>` tags, the evidence path from Step 2, and the four resolved paths (skill directory, plugin root, plugin data, project directory). Tell it not to ask anything.

Save each reply exactly as it came, with the Write tool, to `podcasts/<slug>/work/replies/<segment id>-audit-<round>.json` (a new round number each time, never an old file). Never pass a reply or any part of it through a shell command: its words come from the sources. Then check each segment's reply, one command at a time, naming the turn ids you sent:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/podcast/verdicts.py" "podcasts/<slug>/episode.json" --turns <t1,t2,...> --audit "podcasts/<slug>/work/replies/<segment id>-audit-<round>.json" --evidence "podcasts/<slug>/work/.academic-helper/evidence.json"
```

Only the script writes `pass` or `fail` into an `audit` field; by hand you may only set `pending` or `rewritten`. Its exit code:

- `0`: written. Read which turns failed from its output.
- `1`: nothing written: a turn has no row, has two rows, its pieces do not rebuild the spoken line, a passed piece does not rest on a page the turn cites, or the reply cannot be read. The first line lists the turns to send again; each `- turn ...` line says which one has the problem. Send them again with the same prompt as before, never with the script's message in it (it names the expected page), and save the new reply. If the same turn has a problem line twice, repair only that turn, then audit the segment again; an unreadable reply or an extra row is never a reason to rewrite a turn.
- `3`: nothing written yet: the turns it names need the second check. Dispatch one `podcast-claim-checker` Agent call for exactly those turns, with `model: opus` and the first-pass verdict and reason in each turn's block. Save its reply the same way (`<segment id>-second-<round>.json`) and run the same command again with `--second "<that file>"`. Its answer decides those turns only.
- `2`: the check could not run and nothing was written: fix what the message names and run it again. If it asks for a page as "p. N", correct that passage's `locator` in the podcast's own evidence file from the source, never its `quote`.

A turn that failed goes through `${CLAUDE_SKILL_DIR}/references/podcast-repair.md`: rewrite it (never delete it), set its status to `rewritten`, audit it again in the same way, and repeat up to `podcast.repairCycles` times from the thresholds. After that, rewrite it to an honest spoken uncertainty line (a framing turn, no claims). When every turn passes, set `"factChecked": true` in the episode file.

## Step 6: Dramatize pass (optional)

Offer one polish pass when the script reads stiffly. It may change the wording of framing and question turns only: greetings, bridges, reactions. Claim turns, their text and their claims must stay exactly as they are, and every turn keeps its speaker and its place. Copy the episode first, then edit, then check:

```bash
cp "podcasts/<slug>/episode.json" "podcasts/<slug>/work/episode-before.json"
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/podcast/intent.py" freeze-check "podcasts/<slug>/work/episode-before.json" "podcasts/<slug>/episode.json"
```

Exit 1 means something frozen changed: restore those turns from the copy and run the check again. Do not go on until it exits 0. Every turn on its `check again:` line has an old audit that does not cover its new words or claims: first set each one's `audit` to `{"status": "pending"}` and `factChecked` to `false`, then send them through Step 5, and set `factChecked` back to `true` only when every turn passes. A framing turn that now states a fact needs claims, or goes back to wording without one.

## Step 7: Render

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/podcast/render.py" "podcasts/<slug>/episode.json" --backend <engine> [--fallback <bluetts|kokoro|edge|none>] --profile ".academic-helper/profile.md" --out "podcasts/<slug>" --evidence "podcasts/<slug>/work/.academic-helper/evidence.json" [--final] [--gemini-tier free|paid] [--paid-yes]
```

Say the cloud notice from Engine choice first, if it applies.

A render can take 15 to 30 minutes, and a command run in the foreground is cut off after 10, so always start it in the background (`run_in_background: true`). Look at its output now and then and tell the author how far it is, from the progress lines ("Part 2 of 5", "line 3 of 12 done", or how long Gemini has been working). A part that stops making progress is stopped on its own, so do not end a render only because it is slow. If the author wants to stop it, stop the background task. If that is not possible, the first output line gives the process number: run `kill <number>` (Windows: `taskkill /PID <number> /T /F`), never `kill -9`. Either way the voice engine stops with it.

Exit codes (130 or 143 means it was stopped):

- `0`: done.
- `2`: the audit gate refused (some turn, of any kind, is not `pass`). Tell the author in plain words that a line is not yet checked against the sources. Go back to Step 5. Never edit an `audit` field by hand to get past it.
- `3`: nothing was sent to Gemini, because the key's tier is not stated, the price has no yes yet, or the price in the settings is missing or not valid. Follow Engine choice, point 5. With no valid price only a free-tier key can go on (`--gemini-tier free`); on a billed key, use a free voice.
- Anything else: report the message in plain words and offer to try another engine. If the message says a part failed and the fallback is off or not installed, offer to install the fallback voice or to run with `--fallback`.

If an Edge render stops partway, run the same command again: it continues, and only the lines not yet spoken are sent to Microsoft.

When a render does not end with `0`, tell the author that the last finished episode in the folder is untouched: the audio, chapters and show notes are only replaced together, after all three are ready. If the message says an episode file is open in another program, ask them to close it; the message also says where the finished new files are.

If the render fails only because of the peak (too high, or it cannot be read), the earlier episode is not replaced, the spoken parts are kept, and the last line of the message is the one command that finishes the episode from them without speaking or paying again: use it instead of rendering anew. If it fails on the peak again, run the command it prints then, which starts with more room.

After a `0`, if the result line lists `fallbackChunks` (the part titles; `fallbackSegments` holds their segment ids), tell the author which parts a fallback voice spoke, so they know which parts sound different. Pass on any line starting with `Warning:` in plain words.

Adding `--keep-audio "podcasts/<slug>/work/audio"` keeps the spoken parts. `--from-audio` with the same folder, instead of `--backend`, makes the episode again without speaking or paying again, as long as the script is unchanged. Use `--keep-audio` for a `gemini` render.

The show notes list, segment by segment, each quoted passage with its source title and the page the evidence gives, then the sources. When the render is done, fill the exact Trove pages into them. The script writes "Trove: title, page N" under each quote (keeping the evidence's own citation as "cited as" when it differs), or a flag where it could not find the quote:

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/podcast/locate.py" "podcasts/<slug>/show-notes.md" --evidence "podcasts/<slug>/work/.academic-helper/evidence.json" --aw "${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD"
```

## Output

The episode is in `podcasts/<slug>/`:

- `episode.mp3`: the audio.
- `episode.json`: the checked script.
- `show-notes.md`: what each segment quotes and where to find it, and the list of sources.
- `chapters.json`: one chapter per segment.

Tell the author where these are and how long the episode is. Mention that `work/` holds the podcast's own evidence (and, in `work/edge-lines`, lines an unfinished Edge render already spoke) and can be deleted.

With `--nlm`, skip Steps 4 to 7 and follow the NotebookLM route, which is described in the section "## NotebookLM route" of this file.

## NotebookLM route

Used only when the author passes `--nlm`. NotebookLM makes the voices itself, so the plugin's own script, audit and render (Steps 4 to 7) are not used.

**Skip with a plain message when NotebookLM is not available.** If `tools.notebooklm.enabled` is false in `.academic-helper/profile.md`, say: "NotebookLM isn't turned on yet. Ask me to update your tools and I'll help you connect it; then I can make this episode with it." If the `mcp__notebooklm-mcp__*` tools are not in this session, say that the NotebookLM connector is not installed. Offer the plugin's own voices instead, and stop.

Otherwise do Steps 1 to 3 as above (sources approved, evidence, outline approved), then:

1. `mcp__notebooklm-mcp__notebook_create` with the episode title.
2. `mcp__notebooklm-mcp__source_add` once for each approved Trove source, with that source's page text, fetched with `"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$PWD" library read --source "<id>" --all`.
3. `mcp__notebooklm-mcp__studio_create` with type "audio", the language from `--lang`, and the approved outline as the focus prompt. If `studio_create` accepts no focus prompt, add the outline with `source_add` as one more source instead.
4. Poll `mcp__notebooklm-mcp__studio_status` until the audio is ready. It may take a few minutes.
5. `mcp__notebooklm-mcp__download_artifact` into `podcasts/<slug>/`.

Write `podcasts/<slug>/show-notes.md` headed "Not fact-checked: made by NotebookLM from these sources", then the list of sources and the approved outline. If you write `podcasts/<slug>/episode.json`, set `"nlm": true` and `"factChecked": false` in it.

Tell the author where the audio is, and that this episode was not checked against the pages: it is not fact-checked, so do not quote it as if it were.
