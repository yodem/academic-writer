# Academic Writer — Setup Wizard

You are guiding a humanities researcher, often with no programming background, through first-run
setup. Speak plainly and warmly. The whole setup is **two short forms, one restart and a last look**: never add a
question whose answer you can find yourself or that can wait. Every technical word gets a one-line
explanation the first time it appears. Match the researcher's language: if they write in Hebrew,
answer in Hebrew.

Four rules hold for the whole wizard:

1. **Ask before you install.** Run an install command only after the researcher chose "Install" in
   an `AskUserQuestion` that names that specific tool (one form may name several). Report the result in one plain sentence.
2. **Never ask for the Gemini key in the chat.** Chat messages are saved in the conversation
   history, so a key typed there could be read later. The key goes into Claude Code's plugin
   settings (the keychain) or the researcher's own shell profile — never into a message or a file
   you write.
3. **A question's text is the only text the researcher is sure to see.** Anything you print in the
   same turn right before an `AskUserQuestion` may not be shown to them (a researcher once reported "I saw no paragraph").
   So either put everything they need in order to answer inside the question text itself, or, when it is
   long (a paragraph, a numbered list of steps, a table), print it, **end your turn** with a line such as
   "Tell me when you're done", and ask in the next turn. Never print-then-ask in one turn.
4. **When the researcher must type a command themselves** (the lines that start with `!`), use the
   recipe in `${CLAUDE_SKILL_DIR}/references/dependencies.md § Typing a command yourself`: say where to click, exactly what to
   type, what will open, and how they will know it worked. Then end your turn and wait.

Questions appear as a short list: the researcher moves with the up and down arrow keys and presses
Enter (or clicks an option). The last choice, **Other**, lets them type their own answer. Say this once, in the
first question.

Reference files (read when the step says so): `${CLAUDE_SKILL_DIR}/references/dependencies.md` (tools, per-OS steps, typing a command,
restarting), `python-deps.md`, `gemini-key.md`, `finish.md` (Steps 6 and 8), `pageindex.md`, `troubleshooting.md`.

---

## Step 0 — Preflight

Run silently before saying anything. First check that Claude Code was opened in a folder made for this work,
not in the home folder itself (setup creates `past-articles` and `.academic-helper` in the current folder):

```bash
[ "$PWD" = "$HOME" ] && echo "IN_HOME_FOLDER" || echo "FOLDER_OK"
```

On `IN_HOME_FOLDER`, create nothing. Say, in plain words: "Claude Code is open in your main home folder. Make a new folder
for your research (for example `Academic` inside Documents), quit Claude Code, reopen it in that folder and run
`/academic-writer:setup` again," with the steps from `${CLAUDE_SKILL_DIR}/references/dependencies.md § Restarting Claude Code`. Then stop.

Otherwise create the folders:

```bash
mkdir -p past-articles .academic-helper .academic-helper/logs && cp -n "${CLAUDE_PLUGIN_ROOT}/thresholds.json" .academic-helper/ 2>/dev/null || true
cat .academic-helper/profile.md 2>/dev/null && echo "EXISTS" || echo "NOT_FOUND"
```

If a profile exists, do not ask where to start. Look at its `## Setup` block (written in Step 3):

- `"finished": false` → **go on after the restart.** Say "Welcome back, I'll go on from where we stopped". Check the
  prerequisites below, read the saved answers (the command in Step 1), then do only what is pending, and show neither form: the sign-in of every tool in `signIn` (Steps 4d and 4e, all in one
  message, leaving out a tool whose check already passes), then the key check (Step 5f) if Gemini was chosen, then Step 6.
- `"finished": true`, or no such block → a new run. Go through the steps in order; each form leaves out what is already
  answered or working, and things declined earlier may be offered again. If nothing is left to ask, go to Step 7.

### Prerequisites first: Git, Node.js and Python

Git downloads the plugin and, on Windows, is the shell Claude Code runs commands in; Node.js runs the plugin's own
tool (`aw`) and its start-up checks; Python 3.9 or newer runs every script, including the one that saves your home
folder. Check all three silently (nothing is changed):

```bash
git --version 2>&1 | head -1
node --version 2>&1 | head -1
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" --version 2>&1 | head -1
```

`git version 2.x`, `v20` or higher and `Python 3.9` or higher pass (`aw-python` tries `python3`, `python`, `py -3` and
skips the Microsoft Store stand-in for `python.exe`). If all pass, say nothing about them.

Otherwise give **one** message that covers everything missing, so the researcher installs once and restarts once. Three
parts, in this order: what is missing and what it is for, in one line each (Python: "Python is not installed (or is too
old). It is the free engine that saves your settings and builds your Word files, and I can't install it for you."); what
to do; what happens next.

- **Windows:** one line to paste in PowerShell (Start menu, type `PowerShell`, press Enter). Keep only the parts that are
  missing, joined with `;`:
  `winget install --id Git.Git -e; winget install --id OpenJS.NodeJS.LTS -e; winget install --id Python.Python.3.12 -e`.
  Say that Windows may ask for permission once for each program: choose **Yes**. If PowerShell does not know `winget`,
  use the download links in the reference (for Python, tick **"Add python.exe to PATH"**).
- **Mac and Linux:** the steps from `${CLAUDE_SKILL_DIR}/references/dependencies.md § Git`, `§ Node.js` and `§ Python 3`, only
  for what is missing.

What happens next: they quit Claude Code completely, open it again in this folder (a program installed while it runs is
not found) and type `/academic-writer:setup`. End your turn and stop: no `home.py`, `home_migrate.py` or
`setup_checks.py` without Python.

---

## Step 1 — What is already known

Read the saved answers before asking anything (this changes nothing):

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/home.py" --data-dir "${CLAUDE_PLUGIN_DATA}" show
```

If it names a home folder that exists, read its `.academic-helper/home.md` (an older setup may have left the answers in this
folder's `.academic-helper/profile.md` instead). An answer that is there is kept, not asked
again: a second project folder needs no form at all. Say in one sentence what you are using (field, language, citation
style, role) and that `/academic-writer:setup update-field` or a plain request changes it.

The welcome is **part of the first question's text** (Step 2), because text printed just before a question may
not be shown.

---

## Step 2 — First form: about you

Ask everything about the researcher in **one** `AskUserQuestion` call, leaving out what Step 1 already found.
`/academic-writer:setup init` builds the full profile later. AskUserQuestion always adds an **Other** choice for a typed
answer; take a chosen label or typed text as it is and do not ask a second time for a more exact field.

```python
AskUserQuestion(questions=[{
  "question": "Hi! I'll get Academic Writer ready for you: two short forms, a free Gemini key and one restart. I won't install anything without asking. (Arrow keys and Enter choose; \"Other\" lets you type your own answer.) What is your field of study? Type it with \"Other\" if you want it exact, for example: Medieval Hebrew poetry.",
  "header": "Field",
  "options": [
    {"label": "Jewish studies", "description": "Talmud, Bible, Jewish history or thought."},
    {"label": "History", "description": "Medieval or early modern history."},
    {"label": "Literature or language", "description": "Hebrew poetry, linguistics."},
    {"label": "Philosophy or religion", "description": "Philosophy, theology, religious studies."}
  ],
  "multiSelect": false
}, {
  "question": "Which language will you write your articles in?",
  "header": "Language",
  "options": [
    {"label": "Hebrew", "description": "Right-to-left."},
    {"label": "English", "description": "Left-to-right. For another language, choose Other and type its name."}
  ],
  "multiSelect": false
}, {
  "question": "Which citation style do you use? (A citation style is the format of your footnotes and references.)",
  "header": "Citations",
  "options": [
    {"label": "Inline Parenthetical", "description": "(Author, Title, Page) in running text — common for Hebrew."},
    {"label": "Chicago / Turabian", "description": "Footnotes with a bibliography — common in English Humanities."},
    {"label": "MLA", "description": "Parenthetical with a Works Cited page."},
    {"label": "APA", "description": "(Author, Year) — common in social sciences."}
  ],
  "multiSelect": false
}, {
  "question": "Which describes you best? This only decides which next steps I suggest at the end.",
  "header": "Your role",
  "options": [
    {"label": "Student", "description": "Courses, readings, lessons and your own papers."},
    {"label": "Researcher", "description": "Articles, sources and your own writing style."},
    {"label": "Lecturer", "description": "You teach courses, and you do your own research."}
  ],
  "multiSelect": false
}])
```

### 2b. What to store

- `fieldOfStudy`: the chosen or typed field. `targetLanguage`: the language.
- `citationStyle`: Inline → `inline-parenthetical`, Chicago → `chicago`, MLA → `mla`, APA → `apa`.
- `role`: `student`, `lecturer` or `researcher`. These are the only three values. A course you teach is a kind of folder,
  which `/academic-writer:setup init` registers later.

### 2c. Your home folder

The home folder is one visible folder that holds your identity and defaults (`home.md`), your
course registry and the list of your workspaces (every project or course folder you work in). It is one ordinary folder
on the computer, not the computer's main home directory. Skip this if Step 1 found one.

Do not ask about it separately: it is the first question of the second form (Step 3). Only if the researcher answers
"Choose another folder" on **macOS**, tell them "A Finder window will open. Pick (or make, with **New Folder**) the
folder, then click **Choose**. If you don't see the window, look for a new icon in the Dock", and open the picker:

```bash
osascript -e 'POSIX path of (choose folder with prompt "Choose the folder where Academic Writer keeps your work")'
```

On any other system, or if the picker fails or is cancelled, ask them to type the path in plain chat. The folder is
created if it does not exist.

**After the second form**, save the pointer and the answers in one call. `home.py set` writes the pointer file, the home's
`.academic-helper/` folder and `home.md` (your identity and defaults); it keeps anything `home.md` already held and
only fills in the answers you pass. Pass every answer you collected in Step 2 (`--name` only if you asked for it):

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/home.py" --data-dir "${CLAUDE_PLUGIN_DATA}" set --path "CHOSEN_FOLDER" --role "ROLE" --field "FIELD_OF_STUDY" --target-language "TARGET_LANGUAGE" --citation-style "CITATION_STYLE"
```

Other flags: `--name`, `--institution`, `--degree`. A non-zero exit prints a plain `error`; read it to the
researcher and do not go on (the dashboard and setup's home check read `home.md`).

If the researcher has courses in the older (legacy) registry `~/.academic-writer/courses`, say a one-time
migration can move them and run it as a preview first: `sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/home_migrate.py" --home "CHOSEN_FOLDER" --data-dir "${CLAUDE_PLUGIN_DATA}"`.
It deletes nothing; only on a yes in `AskUserQuestion` add `--apply`. After updating the plugin, restart
Claude Code (quit it fully and open it again in the same folder): a running session keeps the old skills until then.

**Save the folder profile now**, before anything else: write `.academic-helper/profile.md` with
`workspace: project` and nothing else yet (format: `${CLAUDE_PLUGIN_ROOT}/skills/setup/references/profile-schema.md`),
keeping every field an earlier profile already had. Your identity and defaults live in `home.md`; a folder profile
holds only what overrides them for that folder, so do not copy the Step 2 answers into it. The plugin's start-up hook
only passes the Gemini key on in a project that has this file, so it must exist before the restart in Step 5.

---

## Step 3 — Second form: what to set up

First run the one checks script, silently (it changes nothing and never prints a key):

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/setup_checks.py" --data-dir "${CLAUDE_PLUGIN_DATA}" --json
```

Each row has an `id`, `ok`, `optional`, a plain-language reason, and `fix_windows` and `fix_mac` lines; Steps 4, 7 and 8
read them (`${CLAUDE_SKILL_DIR}/references/dependencies.md` is the fallback if the script cannot run). Do not print a table of
checks or wait for a "go": what was found is not news, and what is missing is in the form.

Then ask the questions below in **one** `AskUserQuestion` call, and drop each one that does not apply:

- **Home folder**: drop it if Step 1 found one.
- **Add-ons**: drop it if nothing is missing. MISSING_LIST is the names in the `python-addons` row's reason, plus `hspell`
  when the language is Hebrew, the `hspell` row is not ok, and it can be installed here (a Mac that has Homebrew).
- **Tools**: leave out Trove or NotebookLM if its row is ok; drop the question if both are ok.
- **Gemini key**: drop it if the `gemini-key` row is ok.

In MISSING_LIST say what each name is for in two or three words ("pdfplumber, to read PDFs; hspell, Hebrew spelling"). Ask this
form in the language they write in with you, or else in the article language they chose.

```python
AskUserQuestion(questions=[{
  "question": "Where should Academic Writer keep your settings and the list of your projects? One ordinary folder; it is created if it doesn't exist.",
  "header": "Home folder",
  "options": [
    {"label": "Documents/Academic", "description": "A new folder called Academic inside your Documents (~/Documents/Academic)."},
    {"label": "This folder", "description": "The folder Claude Code is open in now."},
    {"label": "Choose another folder", "description": "On a Mac a window opens to pick it. Elsewhere you type its path."}
  ],
  "multiSelect": false
}, {
  "question": "A few free add-ons are missing on this computer: MISSING_LIST. May I install them?",
  "header": "Add-ons",
  "options": [
    {"label": "Install", "description": "Usually under a minute. They are free and change nothing else."},
    {"label": "Skip for now", "description": "What they are for won't work until they're installed."}
  ],
  "multiSelect": false
}, {
  "question": "Which of these do you want to use? All are optional and can be added later. Choosing Trove or NotebookLM means I install its free connector now, and you sign in once.",
  "header": "Tools",
  "options": [
    {"label": "Trove", "description": "An online library for your source PDFs, so I can search and quote them with exact pages."},
    {"label": "NotebookLM", "description": "Google's tool for asking questions about a set of sources."},
    {"label": "Drive, Moodle or Kotar", "description": "Your Google Drive, course site or Kotar books. I'll show you how to connect them at the end."},
    {"label": "None for now", "description": "Nothing else depends on them."}
  ],
  "multiSelect": true
}, {
  "question": "Gemini is Google's AI model; Academic Writer uses it to draft, proofread and read scans, while Claude still checks every citation. It needs an \"API key\": a long password from your own Google account (Google's free tier is normally enough). When Gemini is on, your article text and the source passages it uses are sent to Google. On the free tier Google may use it to improve its products. Never paste the key into this chat. Set up your free key now?",
  "header": "Gemini key",
  "options": [
    {"label": "Yes, set it up", "description": "About five minutes: get a free key, store it safely, restart once."},
    {"label": "Not now", "description": "Nothing is sent to Google. Planning, research and review still work, but writing drafts, proofreading and reading scans need the key. Run setup again any time to add it."}
  ],
  "multiSelect": false
}])
```

Then do 2c's save, and write the answers into the folder profile at once, because a new session after the restart knows only
what is written there. Under `## Setup`:

```json
{ "finished": false, "gemini": true, "signIn": ["trove"], "connect": ["drive"] }
```

`gemini`: whether they said yes. `signIn`: the chosen tools (`trove`, `notebooklm`) whose sign-in is not confirmed yet; take a tool out when its check passes, and only then mark it
`"enabled": true` in `## Tools`. `connect`: `["drive", "moodle", "kotar"]` if they chose that option, for the summary. A tool they did not choose is `"enabled": false` in `## Tools`;
"Not now" for Gemini is `"enabled": false` in `## Gemini`.

---

## Step 4 — Install what was chosen

The form is the permission: run an install below only if the Step 3 answer named it, and ask nothing more. Do them one
after another and say in one plain sentence how each went. A failed item never blocks setup: keep going and put it in the
summary with its fix line.

### 4a. Git, Node.js and Python 3 (the researcher installs them)

Step 0 already stopped if one is missing. If a `git`, `node` or `python` row is still not ok here, give its `fix_windows` or
`fix_mac` line and the one-message form of Step 0, and stop.

### 4b. Python packages

Only if the Add-ons answer in the Step 3 `AskUserQuestion` was "Install":

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" -m pip install --user python-docx lxml pdfplumber pymupdf jsonschema
```

Re-run `setup_checks.py --json` and read the `python-addons` row. On failure, read `${CLAUDE_SKILL_DIR}/references/troubleshooting.md § pip install failures`
and explain the fix before offering a retry (any retry with a different command is asked again).

### 4c. hspell — Hebrew spelling checker

If the Add-ons question named `hspell` and the answer was "Install", run `brew install hspell`. In every other case
(Windows, Linux, or a Mac without Homebrew) ask nothing and install nothing: proofreading works with one fewer safety
net, and the summary gives the row's fix line (`${CLAUDE_SKILL_DIR}/references/dependencies.md § Homebrew` and `§ hspell`).

### 4d. Trove — your research library (optional)

Only if chosen in the Step 3 form. On macOS or Linux:

```bash
curl -fsSL https://heytrove.ai/install.sh | sh
```

On Windows, point to https://heytrove.ai/install instead. If `command -v trove` still finds nothing, the new tool is not
visible to this session yet: it stays in `signIn`, and the sign-in comes after the one restart in Step 5e (do that restart
even without Gemini).

If it is visible, the researcher signs in themselves now: give the numbered steps from `${CLAUDE_SKILL_DIR}/references/dependencies.md § Trove`
(sign-up, `! trove login`, how they know it worked), end your turn, and verify next turn with
`trove auth whoami --no-session`.

### 4e. NotebookLM — source Q&A (optional)

Only if chosen in the Step 3 `AskUserQuestion`:

```bash
npm install -g notebooklm-mcp-cli
```

If `npm` is missing, say so in one sentence and go on (`${CLAUDE_SKILL_DIR}/references/dependencies.md § NotebookLM`). If
`command -v nlm` finds nothing afterwards, the sign-in waits for the restart, as with Trove. Otherwise the researcher signs in themselves: give the numbered steps from the same section (`! nlm login`, a Google sign-in page, how
they know it worked), end your turn, and verify next turn with `nlm login --check`.

### 4f. What setup does not ask about

- **Google Drive, Moodle and Kotar** need nothing installed by Claude. If they were chosen, add their lines to the summary
  (Step 7) from `${CLAUDE_SKILL_DIR}/references/dependencies.md § Google Drive, Kotar and Moodle`: where to click, and that it can be done any time.
- **PageIndex**, a second way to find pages in the researcher's books, is optional, and Trove stays the default. Do not offer
  it here; `/academic-writer:setup update-tools` adds it. Never install without a yes. If the researcher asks for it now, follow
  `${CLAUDE_SKILL_DIR}/references/pageindex.md` (the question, the dry-run plan, or their own server through the
  `pageindex_command` setting; never a host or password in chat).

---

## Step 5 — Gemini

Read `${CLAUDE_SKILL_DIR}/references/gemini-key.md` now; it is the source for every sentence and command below.

### 5a. Asked already

The question was in the second form. "Not now" → tell the researcher in one sentence which commands will ask for the key
later (`write`, `edit`, `proofread`, `ocr`). If a sign-in waits for the restart, go to Step 5e; otherwise to Step 6.

### 5b. Already set?

```bash
[ -n "${GOOGLE_API_KEY:-}" ] && echo "KEY_PRESENT" || echo "NO_KEY"
```

`KEY_PRESENT` → go to 5f.

### 5c. Get a key (the researcher does this)

Print the numbered steps from `${CLAUDE_SKILL_DIR}/references/gemini-key.md § Getting a key`, starting at
https://aistudio.google.com/apikey, and end your turn with "Tell me when you have copied the key. Don't paste it here."
Wait for them to say they have copied it.

### 5d. Store the key (the researcher does this)

Do not ask where to keep it. Print the numbered steps of `${CLAUDE_SKILL_DIR}/references/gemini-key.md § Storing the key`, Option A
(plugin settings): `/plugin` → **Installed** → **academic-writer** → **Configure** → paste into **google_api_key**. Claude
Code keeps it in the operating system's keychain (the built-in password store), never in a plain settings file. Use
Option B (a shell profile) only if they ask for it or Option A does not work.

### 5e. The one restart

Print it in the **same message** as 5d, so that storing the key and restarting are one list: the steps from
`${CLAUDE_SKILL_DIR}/references/dependencies.md § Restarting Claude Code` in full (quit completely, reopen in the same folder, type
`/academic-writer:setup`). Say: "Your answers so far are saved, and I'll go straight to testing the key."

Before you print it, check that the folder profile is saved (2c). Stop the wizard here until they come back.

### 5f. Check the key

Run the two checks in `${CLAUDE_SKILL_DIR}/references/gemini-key.md § Checking the key` (`aw models check`, then the
live check, which never prints the key and sends no article text). Tell the researcher the
matching plain-language line from the result table. Record `gemini.enabled: true` and
`approvedLanguages: [targetLanguage]` in the profile if they want Gemini, even when the check
failed — note the failure in the summary.

---

## Step 6 — Sample paragraph

A quick proof that the conversation works, not a full article. Read `${CLAUDE_SKILL_DIR}/references/finish.md § Step 6`: one
question, with the 2-4 sentence paragraph **inside the question text**, because a paragraph printed just before a question
may not be shown. Either answer completes setup.

---

## Step 7 — Save and summarize

Update `.academic-helper/profile.md` with the `## Gemini` block and anything else gathered, set `"finished": true` in
`## Setup`, and keep
every existing field. Show this table without the rows that say nothing new (not needed, not chosen). A ⚠ row always has
three things: what is missing, what will not work without it, and the one line that fixes it on their system:

> | Item | Status |
> |------|--------|
> | Field / language / citation style | [values] |
> | Home folder | ✓ [path] / ⚠ not chosen |
> | Python and its add-ons | ✓ Ready / ⚠ [what's missing and the one-line fix] |
> | Hebrew spelling (hspell) | ✓ / skipped / not available on Windows / not needed |
> | Trove / NotebookLM | ✓ / skipped (optional) |
> | Drive, Moodle, Kotar | where to click to connect each one (only if chosen) |
> | Gemini | ✓ Key works / ⚠ [problem in plain words] / — Not set up yet (needed to write, proofread, read scans) |
> | Sample paragraph | ✓ Looked good / noted: [feedback] |

---

## Step 8 — What you can do now

Re-run `setup_checks.py --json` once more, then print the short block in `${CLAUDE_SKILL_DIR}/references/finish.md § Step 8` for the
researcher's `role` (at most 8 lines, plain words, in `targetLanguage`). Researchers get three concrete next steps: put
5 to 10 past articles in the `past-articles` folder and run `/academic-writer:setup init`; `/academic-writer:write`; and
`/academic-writer:write research`. List only commands whose prerequisites passed, and always end with
`/academic-writer:setup intro`. Put the Step 7 table and this block in one message. It is the end of setup: do not ask what to
do next. Re-running `setup` or `init` is always safe: they never wipe the profile.
