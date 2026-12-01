# academic-writer

A Claude Code plugin (TypeScript hooks + `aw` CLI + Python scripts + markdown skills) that helps Humanities
researchers write articles. One researcher, one local machine; never assume team workflows. Version 0.22.x.

## Verify

Run `scripts/verify` (lint, tests, build; prints `verify: PASS` or `verify: FAIL <stage>`).
`scripts/verify --fast` is lint plus the quickest tests; the pre-commit hook runs it.
First time in a checkout: `pip install -r requirements-dev.txt`, `(cd src/hooks && npm ci)`, `(cd src/cli && npm ci)`,
and `jq` on PATH. Enable hooks once with `npm run hooks:install` (sets `core.hooksPath` for this repo only).

## Layout

- `src/skills/<name>/SKILL.md`, `src/agents/*.md`: skill and agent definitions (markdown + YAML frontmatter)
- `src/hooks/`: strict TypeScript hooks, bundled by esbuild; `hooks.json` is the registry
- `src/cli/`: the `aw` CLI (TypeScript, node tests)
- `src/scripts/`: Python helpers (courses, home, activity, setup checks, pageindex)
- `src/thresholds.json`: the only place for numeric quality gates
- `src/brand/DESIGN.md`: only source of colours, fonts, sizes, radii
- `plugins/academic-writer/`: BUILT output (tracked); regenerate with `npm run build`, never hand-edit
- `manifests/`, `scripts/`: manifest and build/check scripts; `tests/`: pytest suite; `tests/e2e/`: Playwright

## Conventions that cause mistakes if unknown

- Hooks must silently skip in projects without `.academic-helper/profile.md`.
- Never inline thresholds; read `thresholds.json`. Never use `any` in TypeScript.
- Do not hand-edit generated blocks in `src/guide/index.html` or `src/skills/help/SKILL.md`; edit skill
  frontmatter and run `python3 scripts/gen-guide.py`.
- Skill descriptions need "Use when..." trigger phrases. User-facing text is plain words for non-technical researchers.
- Write only inside `CLAUDE_PROJECT_DIR` and `${CLAUDE_PLUGIN_DATA}`, never elsewhere under `$HOME`.
- Do not track internal process notes (plans, handoffs, `.team/`); `scripts/check-no-private-refs.sh` enforces it.
- Version must agree everywhere: `python3 scripts/version-sync.py --check` (`--fix` repairs).
- Never read or commit `.academic-helper/secrets.json` or `.env*`.

## More

- Commands, slash-command table, agents, pipeline pattern, anti-patterns: `CLAUDE.md` (below its import)
- `docs/library-routes.md`, `docs/first-time-flow-technical.md`, `docs/proofread-feature.md`
- CI: `.github/workflows/ci.yml` (existing gates) and `.github/workflows/verify.yml` (runs `scripts/verify`)
- `.claude/settings.json` is gitignored by design here (a test enforces it): deny rules and the Stop hook live in the local file
