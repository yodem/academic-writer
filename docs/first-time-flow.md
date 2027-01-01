# Academic Writer: your first session

A step-by-step walkthrough for a researcher using Academic Writer for the first time, from install to a first Word draft. The same steps, with more detail on each, are in the offline guide: type `/academic-writer:setup intro` in Claude Code.

---

## Before you start

- **Claude Code** installed ([claude.com/claude-code](https://claude.com/claude-code)).
- **A Google account**, for a free Gemini API key. Setup shows you how to get it.
- **Microsoft Word** or a compatible program.
- Optional but recommended: **5 to 10 of your published papers** (PDF or Word), so the plugin can learn your style, and **your source texts** as PDFs.

Plan on about ten minutes for setup, a little more for init, and 30 to 60 minutes for a first article, depending on length.

---

## 1. Install (once)

In Claude Code, type each line and press Enter:

```text
/plugin marketplace add yodem/academic-writer
/plugin install academic-writer@yodem
```

Then type `/reload-plugins` so the new commands appear (or quit Claude Code and open it again). Start Claude Code **inside your research folder**. The plugin keeps one profile per folder, so always start Claude Code from the same folder for the same project.

---

## 2. Setup: `/academic-writer:setup`

Two short forms, one restart and a last look.

1. **About you:** your field, article language, citation style (Inline Parenthetical, common for Hebrew, Chicago / Turabian, MLA or APA) and role. Setup remembers the answers for your next project folder too.
2. **What to set up:** where to keep your settings, whether to install the free add-ons that are missing, which optional tools you want (Trove, NotebookLM, or help connecting Google Drive, Moodle or Kotar) and whether to set up a free Gemini key. You see only what is missing on your computer, and setup **installs nothing you did not choose here**. If Git, Node.js or Python is missing, setup stops before the forms with one message that covers all of them: you install those yourself (on Windows, one line to paste).
3. **Gemini.** Your article text is sent to Google when Gemini is on, and the key must not be pasted into the chat. Setup walks you through getting a free key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) and storing it in the plugin settings (`/plugin` → **Installed** → **academic-writer** → **Configure** → **google_api_key**, kept in your keychain).
4. **One restart.** Quit Claude Code, open it again in the same folder and run `/academic-writer:setup`. It goes straight to testing the key, without sending any article text.
5. **A sample paragraph**, so you can see the tone, then a summary of what is ready, what is missing and the one line that fixes it.

Gemini is technically optional, but in this version drafting, evidence extraction, proofreading and OCR all run on Gemini. Without a key, those steps stop with a "missing Google API key" message.

---

## 3. Your style and sources: `/academic-writer:setup init`

Put your published papers into the `past-articles` folder that setup created, then run `/academic-writer:setup init`.

- It asks your full name (used as the key for your voice profile), confirms field, language and citation style, and which languages you want abstracts in.
- It reads your papers and builds a **style fingerprint**: sentence length and structure, vocabulary and register, how you build paragraphs, your tone and stance, preferred transitions, citation density, and how you open and close. **You review it and correct anything** before it is saved.
- It sets up your **voice profile** (a set of 12 to 20 paragraphs from your papers that you pick as examples of your writing), or reuses the one you already have. The voice profile is shared by all your projects.
- If you use Trove, it helps you add and list your sources.

`/academic-writer:setup init --quick` does a faster version: no computed style analysis, no voice setup, no sources.

Before your first article, `/academic-writer:write` checks that your voice profile exists. If it does not, it asks you to run `/academic-writer:setup voice`.

---

## 4. Your first article: `/academic-writer:write`

**The conversation (you decide):**

1. Describe the topic and choose the language.
2. Pick the sources for this article.
3. State your thesis in your own words. If you used `/academic-writer:write ideate` first, its research brief is the starting point.
4. The plugin extracts **verified evidence**: passages whose quotations match the source word for word. You can mark passages that must appear.
5. Shape the outline together. You approve each section's claim; drafting does not start until every claim is approved.

**The drafting (the plugin works, you wait):**

6. Gemini drafts each section in dependency order, in your style, with the introduction and conclusion last. Automatic checks reject any draft that cites a source not on your list, quotes text not in the verified evidence, or breaks your style rules or length limits.
7. Claude checks every paragraph's citations. Failed paragraphs are rewritten; any that still fail after the allowed attempts are marked `[NEEDS REVIEW]` and named in the final report.
8. A synthesis pass prepares transitions between paragraphs. It never changes a citation.
9. You get a `.docx` with Word footnotes, and a review copy of it where those transitions, punctuation fixes and citation notes wait as suggestions and comments for you to accept or reject. Claude tells you where it is.

**Then:**

10. Open it in Word, add comments or tracked changes, save and close, and run `/academic-writer:write revise`. It gives every open comment one answer (a suggestion, a reply, a question or a reason why not), asks you to confirm, and makes a new Word file. For readers' comments first, run `/academic-writer:write review`.

---

## After your first article

| Command | When to use it |
|---|---|
| `/academic-writer:write` | Start another article. |
| `/academic-writer:write revise` | Answer the comments in your Word file, with suggestions you accept or reject. |
| `/academic-writer:write edit` | Larger revisions: several passages, tone, structure, evidence. |
| `/academic-writer:write edit-section` | A quick fix to one section. |
| `/academic-writer:write proofread` | A final typo, language and editorial pass before submission. |
| `/academic-writer:write review` | Readers' comments in your Word file (argument first, then language) and a six-part scorecard. `--book` for a whole book. |
| `/academic-writer:write research` | Check a claim or explore a topic in your sources. |
| `/academic-writer:setup health` | Check that everything still works, with a fix for anything missing. |
| `/academic-writer:setup help` | The short command list. |

To change your field or turn Trove or NotebookLM on or off, ask in plain words ("change my field to ...", "turn on Trove"); Claude updates the profile.

---

## What you can rely on

1. **Citations come from your sources.** Drafts may quote only verified passages, code checks reject unknown sources and unverified quotes, and Claude audits every paragraph. Anything still unresolved is marked for you, never passed silently.
2. **Your thesis is yours.** The plugin records it exactly as you wrote it and does not draft until you approve the outline.
3. **Your original files are not overwritten.** Proofreading writes a separate corrected copy; review and revise make a new Word file each time, and every change in it is a suggestion you can refuse. A comment cannot sit inside a footnote, and no comment does not prove the argument is sound.
4. **You know what leaves your computer.** Conversation and the text Claude reads go to Anthropic; with Gemini on, drafted text and the source passages it uses go to Google. Details: the Privacy section of the [README](../README.md#privacy).
