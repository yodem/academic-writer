# How I use it

One page. You type a command in Claude Code, started in your research folder, or you say what you want in your own words. The full list is in the [README](../README.md#commands).

## Once

1. `/academic-writer:setup` checks the tools and the Gemini key, and asks before it installs anything.
2. `/academic-writer:setup init` builds your profile. Put 3 or more of your published articles in `past-articles/` first.
3. `/academic-writer:setup voice` builds the voice that drafts are written from.

## Four examples

The topics, towns and files below are invented.

**1. A new article.**

```text
/academic-writer:write
I want to argue that the harbour bells of Varnholm kept the working day before the town had a public clock.
```

You pick the sources, state the thesis in your own words and approve each section's claim. You get a Word file with footnotes. Look at every paragraph marked `[NEEDS REVIEW]` yourself.

**2. Comments on the Word file.**

```text
/academic-writer:write revise bells-draft-2.docx
```

You wrote comments such as "shorten this" or "which ledger says that?" in Word, saved and closed it. The plugin groups them, asks you to confirm each group and makes a new file.

**3. Before sending it out.**

```text
/academic-writer:write proofread glovers-guild-paper.docx
/academic-writer:write review
```

Proofread leaves your file as it is and gives you a corrected copy, a report and an editorial memo. Review scores the article and names what is weak.

**4. One claim against your books.**

```text
/academic-writer:write research
Does any of my sources say that the Osterfeld ferry ran on winter nights?
```

Only quotations checked word for word come back. "Not found" means not found in the sources you gave it, not that it is untrue.

## Core, and now and then

- **Core:** `write` and `write revise`; for students, `courses` (the term, the default) and `courses lesson-notes`.
- **Now and then:** `write ideate`, `edit`, `edit-section`, `proofread`, `review`, `research`, `present`, `podcast` and `watch`; `library ingest`, `ingest-book` and `ocr`; `courses dashboard` and `anki`.
- **Rarely:** `library kotar-fetch` and `library-eval`; `setup health`, `update-tools`, `update-field`, `learn`, `help` and `intro`.

## When something is wrong

- `/academic-writer:setup health` says what is missing and how to fix it.
- A run that stops with `CAP_REACHED` hit its money limit. The message names the run; `aw ledger show <run>` shows what it spent.
- A quotation or a source that fails a check is a reason to open the book, not to remove the check.
