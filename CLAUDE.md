@AGENTS.md

# Academic Helper — Claude Code Conventions

- Read docs/README.md first.
- Read docs/product.md and docs/architecture.md before any plan.
- Add an ADR when a decision changes the architecture.

This is a Claude Code plugin for Humanities researchers. The user is a single
researcher on a local machine; the plugin should never assume team workflows.

## Commands

- `npm run build` — build the plugin (esbuild hooks → bundle, copy src/ → plugins/)
- `npm run build:hooks` — rebuild only the TypeScript hooks
- `npm run typecheck` — strict TS check on src/hooks/
- `python3 tests/test_plugin_structure.py` — structural integrity tests
- `npm run clean` — wipe plugins/ and src/hooks/dist/
- `python3 -m pytest -q tests` — full deterministic suite; `npm run test:cli` — `aw` CLI tests; `npm run typecheck:cli` — strict TS check on src/cli/
- `cd src/cli && npm ci` first on a clean checkout: the CLI tests, `typecheck:cli` and `tests/test_pageindex_e2e.py` (which bundles `aw` from src/cli into a temp folder, never reading `plugins/`) all need it; CI and release run the same install before pytest
- `python3 -m pytest -q tests/test_pageindex_*.py` — the built-in PageIndex helper (pilib), indexing and the end-to-end routes with fakes
- `python3 scripts/gen-guide.py` — regenerate the guide/help command lists (`--check` to verify)
- `bash scripts/smoke-built-plugin.sh` — run the built plugin's shipped artifacts
- `bash scripts/check-no-private-refs.sh` — privacy gate over tracked files
- `python3 scripts/check-brand.py --surface all` — brand gate (colours, fonts, sizes, radii only from `src/brand/DESIGN.md`); `python3 scripts/gen-brand-tokens.py` regenerates `margin.css` and the site tokens (`--check` to verify); `python3 scripts/gen-about.py` regenerates the About data from `features.json` (`--check` to verify)
- `npm run test:e2e` — dashboard end to end (Playwright, Chromium and Firefox; fixture servers from `tests/e2e/dashboard/`; `AW_E2E_PORT_BASE` shifts the port block; needs `npm ci` at the repo root and `npx playwright install chromium firefox`; a port stays busy about a minute after a run)

## Source layout

| Path | What |
|---|---|
| `src/skills/<name>/SKILL.md` | Skill definition (markdown + YAML frontmatter) |
| `src/agents/<name>.md` | Agent definition (markdown + YAML frontmatter) |
| `src/hooks/src/lifecycle/*.ts` | TypeScript hook handlers, bundled by esbuild |
| `src/hooks/hooks.json` | Hook registry — what events fire which handlers, and the `modules` entry for the activity mod |
| `src/brand/DESIGN.md` | "The Margin" brand file: the only source of colours, fonts, sizes and radii; generates `margin.css` and the site tokens (source only, not shipped) |
| `src/mod/` | Claude Code mod (TSX) that draws the live activity pane; its logic is unit tested, the pane itself is checked by hand |
| `src/scripts/courses/nightly.py` | `courses.py nightly status\|set --time HH:MM\|off\|run-now [--dry]`: the optional nightly launchd plist (cron line off macOS) and an on-demand run |
| `src/scripts/home.py`, `home_migrate.py` | The home folder, `workspaces.json`, profile merge (`home.md` then workspace overrides) and the previewed, backed-up migration of the old registry |
| `src/cli/src/{comments,review-run,review,revise,suggest,book}.ts` | The article's comment store and `aw review`, `book`, `revise`, `suggest` (see `docs/adr/0008-review-comments.md`) |
| `src/cli/src/work-files.ts` | The one way `aw` writes, appends to or deletes a file of its own in `.academic-helper/`: refuses links and names that lead elsewhere |
| `src/scripts/docx_review.py` | Reads a Word file as paragraphs and writes suggestions, comments and replies into a new copy, never over a file |
| `src/scripts/activity.py`, `src/schemas/activity-event.schema.json` | Reader and schema for `runs/<id>/activity.jsonl`, written by `aw` and the SubagentStop hook (no model call) |
| `src/scripts/setup_checks.py` | One source for health, setup and the dashboard's Setup page (`--json`) |
| `src/thresholds.json` | Single source of truth for all numeric quality gates |
| `src/cli/src/<command>.ts` | `aw` CLI command implementation |
| `src/cli/src/library/` | `aw library` (Trove default, optional PageIndex route, retrieval ledger, report, install, index, backfill); `eval/` is the blind Trove-vs-PageIndex evaluation engine |
| `src/scripts/pageindex/` | `pilib`, the PageIndex helper the plugin installs into `${CLAUDE_PLUGIN_DATA}/pageindex` (pinned commit and hashed requirements in `PINNED.json`, Python 3.9-safe, lazy heavy imports); `aw library install` creates the venv and runs it from here. See `docs/library-routes.md` |
| `manifests/academic-writer.json` | Plugin manifest (name, version, description) |
| `scripts/build-plugins.sh` | Build script — assembles `plugins/academic-writer/` from `src/` |
| `src/guide/index.html` | User guide opened by `/academic-writer:setup intro`; its commands and version blocks are generated |
| `scripts/gen-guide.py` | Regenerates the guide and help command lists from skill frontmatter (`--check` in tests) |

## Agents

| Agent file | Role |
|---|---|
| `src/agents/architect.md` | Generates thesis options or structured article outline |
| `src/agents/auditor.md` | Citation hard gate — verifies claims against sources.json |
| `src/agents/logic-reviewer.md`, `flow-reviewer.md` | The argument, and order and transitions, of a whole article |
| `src/agents/hebrew-reviewer.md`, `grammar-reviewer.md`, `proofread-reviewer.md` | Language, read in sections |
| `src/agents/article-scorer.md` | Scores a whole article on the six dimensions of the scorecard |
| `src/agents/comment-checker.md` | Second reader that judges the reviewers' comments before they go into Word |
| `src/agents/comment-responder.md` | Gives each open comment one outcome in `write revise` |
| `src/agents/book-reader.md`, `book-reviewer.md` | Notes on each chapter, then the comparison of the chapters of a book |
| `src/agents/podcast-auditor.md` | Splits each spoken line of a podcast script into clauses and checks every clause against its quoted passages |
| `src/agents/podcast-claim-checker.md` | Opus re-check, clause by clause, of the negated and interpretive turns the podcast auditor flagged |
| `src/agents/card-writer.md` | Reads a lesson's source pack and returns paragraph breaks, lecture topics, card ideas and cards as JSON |
| `src/agents/card-auditor.md` | Checks each Anki card against its source paragraphs before it can be loaded |

## Writing and review pipeline

1. `write new`: architect and author agree the outline; `aw draft` writes under code gates; the auditor checks each unit (the hard gate).
2. `aw synthesize` saves paragraph-level transition edits and leaves the drafts as they are. The skill creates the DOCX, and `aw suggest finish` writes those edits, punctuation fixes and citation notes as tracked suggestions and comments in a review copy.
3. From then on the Word file is the article. `write review` adds comments, the author answers in Word, `write revise` writes the next copy. Every change is a suggestion with a reason; reviewers never write, code does.

## Conventions

- **Profile-scoped**: every hook must silently skip in projects without `.academic-helper/profile.md`. The `run-hook.mjs:54` outer guard checks for the `.academic-helper/` directory; individual hooks then verify `profile.md` exists. New hooks should include the `profile.md` check.
- **Thresholds**: edit `src/thresholds.json`, never inline numbers in skills or agents.
- **Strict TypeScript**: hooks must compile under `tsc --noEmit`; never use `any` (use `unknown` and narrow).
- **Markdown frontmatter**: skills use documented keys including `name`, `description`, `user-invocable`, `allowed-tools`, and `metadata`. Agents use documented keys including `name`, `description`, `tools`, `model`, and `omitClaudeMd: true`. Add `metadata: {author, version}` to skills.
- **No global pollution**: write only inside `CLAUDE_PROJECT_DIR` and `${CLAUDE_PLUGIN_DATA}`; never write elsewhere under `$HOME`. The one named exception is the home folder the researcher chooses (set through `home.py set`), which holds `home.md`, `workspaces.json` and the course registry. The plugin must be safe to run in any project.

## Plugin invocation

Slash commands are auto-generated from skills with `user-invocable: true`. The `write` and `setup` skills are phase routers (`src/skills/<router>/SKILL.md` and `phases/<phase>.md`); the old per-phase names (`edit`, `revise`, `health`, `voice`, ...) remain only as one-line stubs with `metadata.moved-to`. To add a command, add a skill. To remove a command, set `user-invocable: false` (skill becomes internal).

### User-facing slash commands

| Command | Skill | Purpose |
|---|---|---|
| `/academic-writer:write new` | write (phase `new`; bare `write` runs it) | Start a new article from scratch |
| `/academic-writer:write edit` | write (phase `edit`) | Revise a drafted article (with a Word file: as tracked suggestions) |
| `/academic-writer:write edit-section` | write (phase `edit-section`) | Revise one section only |
| `/academic-writer:write proofread` | write (phase `proofread`) | A Word file: the proofreader's suggestions and comments (`review --only proofread`). Markdown: the `aw proofread` find, verify, memo and apply pipeline, on a copy |
| `/academic-writer:library ocr` | ocr | OCR a scanned PDF/image (or directory) into clean text, page by page: free readers when Surya and Tesseract agree, then Claude, then Gemini for pages Claude cannot read |
| `/academic-writer:setup intro` | setup (phase `intro`) | Open the bundled HTML guide (`src/guide/index.html`) in the browser |
| `/academic-writer:courses` | courses | Set up terms and course resources, validate them, sync LMS readings, and run the daily scan |
| `/academic-writer:courses dashboard` | dashboard | Serve the local course dashboard (127.0.0.1 only): overview, week agenda and a page per course, live over SSE |
| `/academic-writer:courses lesson-notes` | lesson-notes | Turn course recordings and NotebookLM transcripts into structured Trove lesson pages |
| `/academic-writer:courses anki` | courses (phase `anki`) | Turn one lesson's lecture and readings into checked Hebrew Anki cards and load or update them |
| `/academic-writer:library kotar-fetch` | kotar-fetch | Download a Kotar book's cited pages as one PDF (one browser step for page tokens, the rest scripted) |
| `/academic-writer:setup init` | setup (phase `init`) | Full onboarding (first install); pass `--quick` for fast onboarding |
| `/academic-writer:setup` | setup (phase `setup`; bare `setup` runs it) | Guided first-run wizard (Gemini key, Python tools, sample paragraph) — by name only: the `setup` router does not advertise this phase and tells Claude not to start it from a loose request |
| `/academic-writer:write research` | write (phase `research`) | Investigate a topic |
| `/academic-writer:library ingest` | ingest | Upload one article or chapter to the source library with printed page numbers and a citation guide |
| `/academic-writer:library ingest-book` | ingest-book | Upload a whole book (multi-volume, scanned, EPUB) with a navigable hinted table of contents |
| `/academic-writer:library library-eval` | library-eval | Compare Trove and PageIndex on the author's own article: anonymised A/B pairs judged on a private page, then the unblinded report |
| `/academic-writer:write ideate` | write (phase `ideate`) | Frame a research question |
| `/academic-writer:write review` | write (phase `review`) | Reviewers leave comments and suggestions in the Word file, plus a scorecard; `--book` for a whole book |
| `/academic-writer:setup health` | setup (phase `health`) | Check integration health |
| `/academic-writer:setup help` | setup (phase `help`) | Short command list and first steps (list generated by `scripts/gen-guide.py`) |
| `/academic-writer:setup voice` | setup (phase `voice`) | Manage the shared voice store: migrate, pick exemplars, derive writing moves, sync |
| `/academic-writer:write revise` | write (phase `revise`) | Give every open comment an outcome in the next Word copy; `--book` for a book, `--editor` to learn an editor's conventions |
| `/academic-writer:write podcast` | write (phase `podcast`) | Turn a topic or article into a cited, fact-checked audio episode from your Trove sources |
| `/academic-writer:write watch` | write (phase `watch`) | Show what Academic Writer is doing right now: current step, progress and anything the checker rejected |

## Anti-patterns

- Don't inline thresholds — read `thresholds.json`.
- Don't run cognetivy — it was removed.
- Don't create `.academic-helper/` outside the setup or init skills. The one exception is the podcast's own work folder, `podcasts/<slug>/work/.academic-helper/`, which the write podcast phase makes so that the article's evidence file is never written.
- Don't author skill descriptions that omit "Use when…" trigger phrases.
- Don't hand-edit the generated blocks in `src/guide/index.html` or `src/skills/setup/phases/help.md`; change skill frontmatter and run `python3 scripts/gen-guide.py` (the build does it too).
- Don't add PageIndex Cloud (no `cloud.py`, no PageIndex API key): PageIndex is only the pinned local helper or the author's own command.
- Don't call a model from library or eval code except through the author's own `claude`/`codex` (locating agents) and, for PageIndex summaries and OCR, Gemini with the plugin's key given only to that child process.
- Don't track internal process notes (plans, handoffs, audits, `.team/`); `scripts/check-no-private-refs.sh` enforces it.
- User-facing text is for researchers with no technical background: plain words, and ask (AskUserQuestion) before any install.
- Every setup instruction covers Windows, and every external tool the plugin calls has a setup_checks.py row.
