---
name: write
description: "One entry point for the article workflow, run one phase at a time. Use when the author wants to brainstorm a research question, write a new article from scratch, edit a drafted article or one section of it, answer the Word comments and tracked changes, proofread a finished article, review or score an article or a whole book and leave comments in its Word file, check a claim against their sources, prepare a talk, abstract or chapter proposal, make a podcast or audio episode from their sources, or see the progress of a running article, or when the author asks for help with an assignment, quiz or exam."
user-invocable: true
argument-hint: "<phase> [args]"
allowed-tools: [Bash, Read, Write, Edit, Glob, Grep, Agent, Workflow, AskUserQuestion, mcp__notebooklm-mcp__notebook_create, mcp__notebooklm-mcp__source_add, mcp__notebooklm-mcp__studio_create, mcp__notebooklm-mcp__studio_status, mcp__notebooklm-mcp__download_artifact]
metadata: {author: "Yotam Fromm", version: "0.4.0"}
---

# Academic Writer: the article workflow

This skill is a router. Pick one phase, read its file, and follow it. Load one phase file at a time; a phase may hand off to a sibling phase as rule 5 says.

## Phases

| Phase | When to use | File |
|---|---|---|
| `new` | Write a new article from scratch: topic, sources, evidence, thesis, outline, drafting, citation audit, Word file | `phases/new.md` |
| `ideate` | Brainstorm: turn a vague topic into a sharp research question and save a research brief | `phases/ideate.md` |
| `edit` | Revise a drafted article across several passages: tone, structure, argument order or evidence | `phases/edit.md` |
| `edit-section` | Quick revision of one section or passage of an existing article | `phases/edit-section.md` |
| `revise` | Answer the comments and tracked changes in a Word file with suggestions and replies: `<file.docx> [--book <file or folder>] [--editor [original.docx]]` | `phases/revise.md` |
| `proofread` | Proofread a finished article for typos, wrong words and grammar, with a corrected copy and a report | `phases/proofread.md` |
| `review` | Readers' comments and suggestions in the Word file, and a six-part score: `<article> [--round substance\|language\|all] [--book <file or folder>]` | `phases/review.md` |
| `research` | Check a claim or ask what the author's sources say, with verified quotations only | `phases/research.md` |
| `present` | Turn a finished article into a talk outline, abstract with keywords, chapter proposal or study materials | `phases/present.md` |
| `podcast` | Turn a topic or article into a cited, fact-checked audio episode from the author's Trove sources | `phases/podcast.md` |
| `watch` | Show what Academic Writer is doing right now: current step, progress and anything rejected | `phases/watch.md` |

## Resolved paths

These values are filled in when this skill loads. A phase file's own `${CLAUDE_SKILL_DIR}`, `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}` and `$CLAUDE_PROJECT_DIR` are NOT filled in, and the shell may not define them.

- Skill directory: `${CLAUDE_SKILL_DIR}`
- Plugin root: `${CLAUDE_PLUGIN_ROOT}`
- Plugin data: `${CLAUDE_PLUGIN_DATA}`
- Project directory: the session's working directory (run `pwd` once to get it)

When a phase shows a shell command, replace those four names with the values above before running it (or `export` them in the same command). When you dispatch a subagent, give it these four values in the prompt.

## How to run

1. If the first word of the arguments is a phase in the table, that is the phase. Everything after it is the phase's arguments. This rule wins over every rule below.
2. No arguments at all (a bare `/academic-writer:write`): run `new`, always, without asking or inferring.
3. The arguments are a single bare word that is not in the table: print the table and stop.
4. Anything else is a request in the author's words, whose first word is not a phase: infer the phase from the request. If two phases fit, ask the author which one. Do not guess.
5. Read exactly one file, `${CLAUDE_SKILL_DIR}/phases/<phase>.md`, and follow it as if it were this skill's body. The one exception: when that phase names a sibling phase file of this router to continue with, read that file too, only at that point. A phase file is read as plain text, so the `${...}` variables inside it are not filled in for you: use the values under "Resolved paths" below.

## Course assignments

When the work is for a course (an assignment, a seminar paper, any graded work), do "Before any help with an assignment" in `${CLAUDE_PLUGIN_ROOT}/skills/courses/SKILL.md` before any phase, and pass the line it gives to every subagent. Without `draft` in the allowed actions, write no text for that work.

## Forked phases

`proofread` and `research` ran in their own context before. Run each as one subagent, not inline: dispatch ONE subagent with the Agent tool, `model: sonnet` and `effort: medium`, whose prompt gives the absolute path `${CLAUDE_SKILL_DIR}/phases/<phase>.md` (tell it to read and follow that file), the four resolved paths and the arguments, then relay its result to the author. Every other phase runs inline. One exception: `proofread` that should end in a Word file (a `.docx` article, or one that already has a Word file, unless the author asks for Markdown only) runs inline too, because it starts an agent of its own; follow the phase file yourself.

A subagent cannot talk to the author, so collect every answer here first and tell the subagent not to ask anything:

- `research`: if the arguments hold no question and `.academic-helper/author-intent.json` does not exist, ask the author in this conversation what they want to find out, then put it in the subagent prompt as `Question: <answer>`.
- `proofread`: when the file is a Word document (`.docx`) and the author wants only a Markdown copy, run `command -v pandoc` here. If it is missing, explain in one sentence that pandoc is a free converter that reads Word files and ask with AskUserQuestion ("Install pandoc now?" — "Yes, install it" / "Skip — I'll give you a .md or .txt file instead"). On yes, install it here as `phases/proofread.md` says and put `Pandoc: installed` in the subagent prompt; on skip, do not dispatch: ask the author for a .md or .txt file instead.

If the subagent still returns `NEEDS INPUT: <question>` (something it could not decide alone), ask the author that question here, then dispatch it again with the same prompt plus the answer. Relay only a finished result.

## Before `new` (short form, full text in `phases/new.md`)

- Voice gate: before Step 1, check the author's voice store in `${CLAUDE_PLUGIN_DATA}/voice/`. When it is missing or empty, ask whether to build it first with `/academic-writer:setup voice`; on "Build my voice first" stop. The exact check and answers are in the "Voice precondition gate" section of `phases/new.md`.
- Existing-article guard: compute the article's slug, and if `articles/<slug>.md` already exists, stop and point the author to `/academic-writer:write edit articles/<slug>.md` (or `edit-section`). The check is in the "existing-article guard" section of `phases/new.md`.
- Preflight: if the author has not run `/academic-writer:setup`, ask them to run it first.
