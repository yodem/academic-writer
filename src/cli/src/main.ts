import { pluginRoot } from './pi.ts';
import { setPathArguments, projectDir, projectDirOr, dataDir } from './paths.ts';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { stepIds } from './routing.ts';
import { runProofread } from './proofread.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { buildEvidence } from './evidence.ts';
import { voiceBundle, voiceCandidates, voiceMigrate, voiceMoves, voiceSync } from './voice.ts';
import { REVISE_COMMANDS, classify, applyPlan, runReviseCli, type RevisePlan } from './revise.ts';
import { draftAll } from './draft.ts';
import { outlineOrder, synthesizeAll } from './synthesize.ts';
import { freeWordName, runSuggestCli, separateDraftTags } from './suggest.ts';
import { editText } from './edit.ts';
import { ocrDocument, exitCodeFor } from './ocr.ts';
import { docxSummary, generateDocx } from './docx.ts';
import { runLibraryCli } from './library/cli.ts';
import { runCommentsCli } from './comments.ts';
import { runReviewCli } from './review.ts';
import { RUN_COMMANDS, runReviewRunCli } from './review-run.ts';
import { runBookCli } from './book.ts';
import { activityShow, runActivityCli } from './activity.ts';

const args = setPathArguments(process.argv.slice(2));
const [command, subcommand, runId] = args;
if (command === 'ledger' && subcommand === 'show' && runId) {
  try {
    dataDir();
    const file = join(projectDir(), '.academic-helper', 'runs', runId, 'usage.jsonl');
    const rows = readFileSync(file, 'utf8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line) as { step: string; input_tokens: number; output_tokens: number; cost_usd: number | null });
    const totals = new Map<string, { input_tokens: number; output_tokens: number; cost_usd: number | null }>();
    for (const row of rows) { const total = totals.get(row.step) ?? { input_tokens: 0, output_tokens: 0, cost_usd: 0 }; total.input_tokens += row.input_tokens; total.output_tokens += row.output_tokens; total.cost_usd = total.cost_usd === null || row.cost_usd === null ? null : total.cost_usd + row.cost_usd; totals.set(row.step, total); }
    process.stdout.write(`${JSON.stringify(Object.fromEntries(totals), null, 2)}\n`);
  } catch (error) { process.stderr.write(`${error instanceof Error && error.message.startsWith('ERROR:') ? error.message : `ERROR ledger: missing run ${runId}`}\n`); process.exitCode = error instanceof Error && error.message.startsWith('ERROR:') ? 3 : 2; }
} else if (command === 'proofread') {
  try {
    const values = new Map<string, string>();
    const positional: string[] = [];
    for (let index = 1; index < args.length; index += 1) {
      const arg = args[index];
      if (arg.startsWith('--') && args[index + 1]) { values.set(arg, args[index + 1]); index += 1; }
      else positional.push(arg);
    }
    const requiredRun = values.get('--run');
    if (!requiredRun) throw new Error('ERROR proofread: --run <id> is required');
    const project = projectDir(); const data = dataDir();
    const only = values.get('--only');
    if (only && !['mechanical','language','editorial'].includes(only)) throw new Error('ERROR proofread: invalid --only value');
    const result = await runProofread({ article: positional[0], runId: requiredRun, venue: values.get('--venue'), only: only as 'mechanical' | 'language' | 'editorial' | undefined, out: values.get('--out'), dataDir: data, projectDir: project });
    const summaryCaps = thresholds.budget.proofread as { summaryMaxBytes: number; summaryMemoChars: number; summaryExcerptChars: number };
    let summary = JSON.stringify({ changes: result.changes.length, memo: result.memo.slice(0, summaryCaps.summaryMemoChars), proofed: values.get('--out') ? `${values.get('--out')}/proofed.md` : 'proofed.md', report: result.report, ...(result.incomplete ? { incomplete: 'see report.md' } : {}) });
    if (Buffer.byteLength(summary, 'utf8') > summaryCaps.summaryMaxBytes) summary = JSON.stringify({ changes: result.changes.length, report: 'report.md', ...(result.incomplete ? { incomplete: 'see report.md' } : {}) });
    process.stdout.write(`${summary}\n`);
    if (result.incomplete) process.exitCode = 4;
  } catch (error) {
    const message = error instanceof Error ? error.message : 'ERROR proofread: unknown failure';
    process.stderr.write(`${message}\n`);
    process.exitCode = message.includes('CAP_REACHED') ? 4 : 2;
  }
} else if (command === 'models' && subcommand === 'check') {
  process.stdout.write(`Configured Gemini steps: ${stepIds.join(', ')}\nLive model verification requires GOOGLE_API_KEY.\n`);
} else if (command === 'revise' && REVISE_COMMANDS.includes(subcommand ?? '')) {
  process.exitCode = runReviseCli(args.slice(1));
} else if (command === 'revise') {
  try {
    dataDir(); projectDir();
    const fileArg = args[args.indexOf(subcommand === 'classify' ? '--items' : '--plan') + 1];
    if (!fileArg) throw new Error('ERROR revise: --items/--plan path required');
    const input = JSON.parse(readFileSync(fileArg, 'utf8')) as unknown;
    if (subcommand === 'classify') {
      process.stdout.write(`${JSON.stringify(await classify(input, args[args.indexOf('--run') + 1] ?? 'revise'))}\n`);
    } else if (subcommand === 'apply') process.stdout.write(`${JSON.stringify(await applyPlan(input as RevisePlan))}\n`);
    else throw new Error('ERROR revise: expected prepare, check, audit, build, classify or apply');
  } catch (error) { process.stderr.write(`${error instanceof Error ? error.message : 'ERROR revise: unknown failure'}\n`); process.exitCode = 2; }
} else if (command === 'evidence' && subcommand === 'build') {
  const value = (name: string): string | undefined => {
    const position = args.indexOf(name);
    return position >= 0 ? args[position + 1] : undefined;
  };
  const list = (name: string): string[] => (value(name) ?? '').split(',').map(item => item.trim()).filter(Boolean);
  const runIdValue = value('--run');
  try {
    if (!runIdValue) throw new Error('ERROR evidence.build: --run is required');
    const result = await buildEvidence({ sources: list('--sources'), sefaria: list('--sefaria'), intent: value('--intent'), runId: runIdValue });
    process.stdout.write(`${JSON.stringify({ sourceCount: result.sources.length, passageCount: result.passages.length, ...(result.incomplete ? { missing: result.incomplete.missing } : {}) })}\n`);
    if (result.incomplete) process.exitCode = 4;
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : 'ERROR evidence.build: unknown failure'}\n`);
    process.exitCode = error instanceof Error && error.message.includes('CAP_REACHED') ? 4 : 1;
  }
} else if (command === 'voice') {
  try {
    dataDir();
    projectDir();
    if (subcommand === 'migrate') process.stdout.write(`${voiceMigrate(args[args.indexOf('--from') + 1] ?? projectDir())}\n`);
    else if (subcommand === 'exemplars') process.stdout.write(`${JSON.stringify(voiceCandidates(args[args.indexOf('--corpus') + 1] ?? ''), null, 2)}\n`);
    else if (subcommand === 'bundle') {
      const bundle = await voiceBundle({ n: Number(args[args.indexOf('--n') + 1] ?? thresholds.voice.bundle.exemplars), pairs: Number(args[args.indexOf('--pairs') + 1] ?? thresholds.voice.bundle.pairs), runId: args[args.indexOf('--run-id') + 1] ?? 'default' });
      process.stdout.write(`${bundle.path}\n`);
    } else if (subcommand === 'moves') process.stdout.write(`${await voiceMoves(args[args.indexOf('--run-id') + 1] ?? 'voice-moves')}\n`);
    else if (subcommand === 'push' || subcommand === 'pull') {
      const over = args.indexOf('--over-version');
      if (over >= 0 && !/^\d+$/.test(args[over + 1] ?? '')) throw new Error('ERROR voice: --over-version needs a whole number of 0 or more');
      process.stdout.write(`${voiceSync(subcommand, { takeTrove: args.includes('--take-trove'), allowEmpty: args.includes('--allow-empty'), overVersion: over >= 0 ? Number(args[over + 1]) : undefined })}\n`);
    }
    else throw new Error('ERROR: expected aw voice migrate|exemplars|bundle|moves|push|pull');
  } catch (error) {
    const message = error instanceof Error ? error.message : 'ERROR voice: unknown failure';
    process.stderr.write(`${message}\n`);
    process.exitCode = message.includes('no voice store') ? 3 : 2;
  }
} else if (command === 'draft') {
  try {
    const value = (name: string): string | undefined => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
    const runId = value('--run'); const outlinePath = value('--outline');
    const flowArg = value('--flow') as Parameters<typeof draftAll>[1]['flow'];
    if (flowArg !== undefined && !['write', 'edit', 'edit-section'].includes(flowArg)) throw new Error('ERROR draft: --flow must be write, edit or edit-section');
    if (!runId || !outlinePath) throw new Error('ERROR draft: --outline and --run are required');
    const result = await draftAll(JSON.parse(readFileSync(outlinePath, 'utf8')) as Parameters<typeof draftAll>[0], { runId, unit: value('--unit'), feedbackFile: value('--feedback-file'), flow: flowArg });
    process.stdout.write(`${JSON.stringify({ drafted: result.drafted, failures: result.failures })}\n`);
    if (result.failures.length) process.exitCode = 2;
  } catch (error) { const message = error instanceof Error ? error.message : 'ERROR draft: unknown failure'; process.stderr.write(`${message}\n`); process.exitCode = 1; }
} else if (command === 'synthesize') {
  try {
    const i = args.indexOf('--run'); const runId = i >= 0 ? args[i + 1] : undefined;
    if (!runId) throw new Error('ERROR synthesize: --run is required');
    process.stdout.write(`${JSON.stringify(await synthesizeAll({ runId }))}\n`);
  } catch (error) { process.stderr.write(`${error instanceof Error ? error.message : 'ERROR synthesize: unknown failure'}\n`); process.exitCode = 1; }
} else if (command === 'edit') {
  try {
    const value = (name: string): string | undefined => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
    const runId = value('--run'); const textFile = value('--text-file'); const language = value('--lang');
    const instruction = value('--instruction') ?? (value('--instruction-file') ? readFileSync(value('--instruction-file') as string, 'utf8') : undefined);
    if (!runId || !textFile || !instruction || (language !== 'he' && language !== 'en')) throw new Error('ERROR edit: --text-file, --instruction or --instruction-file, --lang he|en, and --run are required');
    process.stdout.write(`${JSON.stringify(await editText({ runId, textFile, instruction, language, out: value('--out'), section: args.includes('--section') }))}\n`);
  } catch (error) { process.stderr.write(`${error instanceof Error ? error.message : 'ERROR edit: unknown failure'}\n`); process.exitCode = 1; }
} else if (command === 'ocr') {
  try {
    const value = (name: string): string | undefined => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
    const runId = value('--run'); const input = value('--input'); const language = value('--lang'); const format = value('--format'); const engine = value('--engine') ?? 'auto'; const source = value('--source') ?? 'required';
    if (!runId || !input || !['he','en','mixed'].includes(language ?? '') || (format && !['concise','detailed'].includes(format)) || !['auto','gemini','claude','local'].includes(engine) || !['required','additional'].includes(source)) throw new Error('ERROR ocr: --input, --lang he|en|mixed, and --run are required; --format must be concise|detailed; --engine must be auto|gemini|claude|local; --source must be required|additional; --confirm-cost lifts the Gemini page cap; --gemini-model and --claude-model (stronger model, one run) need --confirm-cost');
    const confirmCost = args.includes('--confirm-cost');
    const result = await ocrDocument({ confirmCost, geminiModel: value('--gemini-model'), claudeModel: value('--claude-model'), runId, input, language: language as 'he'|'en'|'mixed', pages: value('--pages'), format: format as 'concise'|'detailed'|undefined, out: value('--out'), engine: engine as 'auto'|'gemini'|'claude'|'local', source: source as 'required'|'additional' });
    process.stdout.write(`${JSON.stringify(result)}\n`);
    if (exitCodeFor(result)) process.exitCode = exitCodeFor(result);
  } catch (error) { process.stderr.write(`${error instanceof Error ? error.message : 'ERROR ocr: unknown failure'}\n`); process.exitCode = 1; }
} else if (command === 'docx') {
  try {
    const value = (name: string): string | undefined => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
    const runId = value('--run'); const outline = value('--outline'); let out = value('--out');
    if (!runId || !outline || !out) throw new Error('ERROR docx: --outline, --run, and --out are required');
    // never over a Word file that exists, and never a name an earlier review uses
    out = freeWordName(projectDir(), out);
    separateDraftTags(projectDir(), runId, outlineOrder(outline));
    const result = generateDocx({ outlinePath: outline, runId, out, title: value('--title'), coverFile: value('--cover-file'), abstractFile: value('--abstract-file'), formatFile: value('--format-file'), projectDir: projectDir(), dataDir: dataDir(), pluginRoot: pluginRoot() });
    process.stdout.write(`${docxSummary(result, out)}\n`);
  } catch (error) { process.stderr.write(`${error instanceof Error ? error.message : 'ERROR docx: unknown failure'}\n`); process.exitCode = 1; }
} else if (command === 'activity' && (subcommand === 'start' || subcommand === 'step' || subcommand === 'end')) {
  try { process.stdout.write(`${runActivityCli(subcommand, args, projectDirOr())}\n`); } catch (error) { process.stderr.write(`${error instanceof Error ? error.message : 'ERROR activity: unknown failure'}\n`); process.exitCode = 2; }
} else if (command === 'activity' && subcommand === 'show') {
  const value = (name: string): string | undefined => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
  const run = value('--run');
  if (!run && !args.includes('--latest')) { process.stderr.write('ERROR activity: --run <id> or --latest is required\n'); process.exitCode = 2; }
  else { try { process.stdout.write(`${activityShow({ run, latest: !run }, projectDirOr())}\n`); } catch (error) { process.stderr.write(`${error instanceof Error ? error.message : 'ERROR activity: unknown failure'}\n`); process.exitCode = 2; } }
} else if (command === 'suggest') {
  process.exitCode = runSuggestCli(args.slice(1));
} else if (command === 'comments') {
  process.exitCode = runCommentsCli(args.slice(1));
} else if (command === 'review') {
  process.exitCode = await (RUN_COMMANDS.includes(args[1] ?? '') ? runReviewRunCli(args.slice(1)) : runReviewCli(args.slice(1)));
} else if (command === 'book') {
  process.exitCode = await runBookCli(args.slice(1));
} else if (command === 'library') {
  process.exitCode = await runLibraryCli(args.slice(1));
} else {
  process.stderr.write('ERROR: expected aw models check, aw ledger show <runId>, aw evidence build, aw comments <add|list|respond|mark|import|status>, aw revise <prepare|check|audit|build|classify|apply>, aw review <prepare|collect|gemini|checker|build|checks|--lane ...>, aw book <prepare|confirm|next|gemini|collect|checker>, aw suggest <finish|audit|text|compare>, or aw library <status|index|backfill|install|eval|...>\n');
  process.exitCode = 2;
}
