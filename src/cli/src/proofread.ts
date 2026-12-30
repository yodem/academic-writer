import { ownVoiceFile } from './voice-owner.ts';
import { pluginRoot } from './paths.ts';
import { readFileSync, writeFileSync, mkdirSync, existsSync, rmSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { join, resolve } from 'node:path';
import { allowedEnv } from './library/backends.ts';
import { pythonEnv, pythonProgram } from './python.ts';
import { callGemini } from './gemini.ts';
import { judge } from './judge.ts';
import { routeFor } from './routing.ts';
import { appendLine, AwError, Budget, budgetFor, jsonLines } from './ledger.ts';
import { emit, endRunOnError, startRunOnce } from './activity.ts';
import findPrompt from './prompts/proofread-find.md';
import verifyPrompt from './prompts/proofread-verify.md';
import memoPrompt from './prompts/proofread-memo.md';
import thresholds from '../../thresholds.json' with { type: 'json' };

type Change = { id: string; line: number; before: string; after: string | null; class: string; meaningRisk: 'low' | 'medium' | 'high'; mustCatch?: boolean; status?: string; applied?: boolean; skipReason?: string; occurrence?: number; [key: string]: unknown };
type Chunk = { index: number; id: string; startLine: number; endLine: number; text: string };
type Verdict = { id: string; verdict: 'uphold' | 'refute' };
type Stubs = { find?: (chunk: Chunk) => Promise<Change[]>; verify?: (changes: Change[]) => Promise<Verdict[]>; mustCatch?: () => Promise<Change[]>; memo?: () => Promise<string> };
let stubs: Stubs = {};
export function __stubs(value: Stubs): void { stubs = value; }

const findSchema = { type: 'object', required: ['changes'], properties: { changes: { type: 'array', items: { type: 'object', required: ['id','line','before','after','class','meaningRisk'], properties: { id: { type: 'string' }, line: { type: 'integer' }, before: { type: 'string' }, after: { type: ['string','null'] }, class: { type: 'string' }, meaningRisk: { type: 'string', enum: ['low','medium','high'] }, suggestion: { type: 'boolean' } } } } } };
const verifySchema = { type: 'object', required: ['verdicts'], properties: { verdicts: { type: 'array', items: { type: 'object', required: ['id','verdict'], properties: { id: { type: 'string' }, verdict: { type: 'string', enum: ['uphold','refute'] } } } } } };
const prompt = (file: string): string => file === 'proofread-find.md' ? findPrompt : file === 'proofread-verify.md' ? verifyPrompt : memoPrompt;
type ContractChange = { change_id: string; stage: 'mechanical' | 'language'; line: number; type: string; level: 'letter' | 'word' | 'sentence'; before: string; after: string | null; rationale: string; meaningRisk: Change['meaningRisk']; mustCatch?: boolean; applied?: boolean; skipReason?: string | null; refutedBy?: string[]; occurrence?: number };
function contractChange(change: Change): ContractChange {
  const typeMap: Record<string, string> = { wrong_word: 'word', names_terms: 'word', style_words: 'word', agreement: 'agreement', collocation: 'collocation', syntax: 'syntax', tense: 'tense', register: 'register', punctuation: 'punctuation', typography: 'typography', typo: 'typo' };
  const type = typeMap[change.class] ?? 'word';
  const stage = change.mustCatch || ['typo','punctuation','typography','names_terms','style_words'].includes(change.class) ? 'mechanical' : 'language';
  const skipReason = change.status === 'refuted' ? 'refuted' : change.status === 'triaged-out' || change.after === null ? 'comment-only' : change.status === 'unverified' || change.meaningRisk !== 'low' ? 'meaning-risk' : change.skipReason;
  const applied = typeof change.applied === 'boolean' ? change.applied : skipReason ? false : undefined;
  // Occurrence joins the hash (when present) so two over-cap instances of the
  // same word on the same line get distinct change_ids instead of colliding;
  // every change without it keeps the original hash formula unchanged.
  const idSeed = `${stage}\0${change.line}\0${change.before}${typeof change.occurrence === 'number' ? `\0${change.occurrence}` : ''}`;
  return { change_id: createHash('sha256').update(idSeed).digest('hex').slice(0, 12), stage, line: change.line, type, level: ['typo','punctuation','typography'].includes(type) ? 'letter' : type === 'word' ? 'word' : 'sentence', before: change.before, after: change.after, rationale: typeof change.rationale === 'string' ? change.rationale : 'Proofread suggestion; compare with the surrounding context.', meaningRisk: change.meaningRisk, ...(change.mustCatch ? { mustCatch: true } : {}), ...(applied !== undefined ? { applied } : {}), ...(skipReason ? { skipReason } : {}), ...(typeof change.occurrence === 'number' ? { occurrence: change.occurrence } : {}) };
}

export type RunProofreadOptions = { article?: string; chunks?: number | Chunk[]; runId: string; venue?: string; only?: 'mechanical' | 'language' | 'editorial'; out?: string; dataDir?: string; projectDir?: string; voiceRules?: string; venueProfile?: string };
export type ProofreadResult = { changes: Change[]; memo: string; proofed: string; report: string; /** What the dollar limit left undone. */ incomplete?: string };

/** The replies already paid for, on disk until a run of this output folder is complete: a rerun of the same request does not pay again. */
type Paid = <T>(request: unknown, call: () => Promise<T>, valid: (value: T) => boolean) => Promise<T>;
function paidReplies(path: string): Paid {
  const rows = jsonLines<unknown>(path);
  const saved = rows.filter((row): row is { key: string; value: unknown } => isRecord(row) && typeof row.key === 'string');
  if (saved.length < rows.length) process.stderr.write(`warning: ${path} has ${rows.length - saved.length} row(s) that are no saved reply, left out; what they held may be asked and paid for again\n`);
  const replies = new Map(saved.map((row) => [row.key, row.value]));
  return async <T>(request: unknown, call: () => Promise<T>, valid: (value: T) => boolean): Promise<T> => {
    const key = createHash('sha256').update(JSON.stringify(request)).digest('hex');
    // a reply that is not valid is neither saved nor replayed
    if (replies.has(key) && valid(replies.get(key) as T)) return replies.get(key) as T;
    const value = await call();
    if (valid(value)) appendLine(path, { key, value });
    return value;
  };
}
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null;
function validFind(value: unknown): boolean {
  return isRecord(value) && Array.isArray(value.changes) && value.changes.every((c: unknown) => isRecord(c)
    && typeof c.id === 'string' && Number.isInteger(c.line) && typeof c.before === 'string' && (c.after === null || typeof c.after === 'string')
    && typeof c.class === 'string' && ['low', 'medium', 'high'].includes(c.meaningRisk as string));
}
function validVerdicts(value: unknown, changes: Change[]): boolean {
  if (!isRecord(value) || !Array.isArray(value.verdicts)) return false;
  const answers = new Map(value.verdicts.filter(isRecord).map((v) => [v.id, v.verdict]));
  return changes.every((change) => ['uphold', 'refute'].includes(answers.get(change.id) as string));
}
/** Ask for, and set aside, what this request can need; a reply cut off at that size is asked once more at the step's ceiling. */
async function sized<T>(kind: 'find' | 'verify' | 'memo', units: number, call: (maxOutputTokens?: number) => Promise<T>): Promise<T> {
  const { base, perUnit } = thresholds.proofreadOutput[kind];
  const asked = base + perUnit * units;
  try { return await call(asked); } catch (error) {
    // already asked at the ceiling: the same request again would be cut, and paid for, again
    if (asked >= routeFor(`proofread.${kind}`).maxOutputTokens || !(error instanceof AwError && error.message.includes('MAX_TOKENS'))) throw error;
    return await call();
  }
}
const atLimit = (error: unknown): error is AwError => error instanceof AwError && error.code === 'CAP_REACHED';

/** Run one of the plugin's Python scripts: `pythonCommand([script, ...args])`, under the shared Python discovery and in UTF-8 mode. */
async function pythonCommand(scriptAndArgs: string[], cwd?: string): Promise<string> {
  const [script, ...args] = scriptAndArgs;
  const run = pythonProgram(script as string, args, allowedEnv(process.env, 'script'));
  return await command(run.command, run.args, cwd);
}
async function command(bin: string, args: string[], cwd?: string): Promise<string> {
  return await new Promise((resolvePromise, reject) => {
    const child = spawn(bin, args, { cwd, env: pythonEnv(allowedEnv(process.env, 'script')), stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = ''; let stderr = '';
    child.stdout.setEncoding('utf8').on('data', (data: string) => { stdout += data; });
    child.stderr.setEncoding('utf8').on('data', (data: string) => { stderr += data; });
    child.on('error', reject);
    child.on('close', (code) => code === 0 ? resolvePromise(stdout) : reject(new Error(`ERROR proofread: ${stderr || `${bin} exited ${String(code)}`}`)));
  });
}
function numberedChunks(chunks: Chunk[]): Chunk[] { return chunks.map((chunk, index) => ({ ...chunk, index, text: chunk.text.split('\n').map((line, offset) => /^L\d+\t/.test(line) ? line : `L${chunk.startLine + offset}\t${line}`).join('\n') })); }
async function mapLimit<T, R>(items: T[], limit: number, operation: (item: T) => Promise<R>): Promise<R[]> {
  const results: R[] = new Array(items.length);
  let cursor = 0;
  const workers = Array.from({ length: limit }, async () => {
    while (cursor < items.length) { const index = cursor++; results[index] = await operation(items[index]!); }
  });
  await Promise.all(workers);
  return results;
}
async function find(chunk: Chunk, options: RunProofreadOptions, budget: Budget, hspell: Change[], paid: Paid): Promise<Change[]> {
  const ask = async (system: string, parts: string[]): Promise<unknown> => {
    const reply = await paid([system, parts], () => sized('find', Buffer.byteLength(chunk.text, 'utf8'), async (maxOutputTokens) => (await callGemini({ step: 'proofread.find', system, parts, responseSchema: findSchema, runId: options.runId, budget, maxOutputTokens })).json), validFind);
    if (!validFind(reply)) throw new AwError('ERROR', 'proofread.find', `invalid reply for chunk ${chunk.index}; it was not saved, so running the command again asks for it again`);
    return reply;
  };
  const raw = stubs.find ? await stubs.find(chunk) : await ask(prompt('proofread-find.md'), [`Chunk ${chunk.index}; absolute lines ${chunk.startLine}-${chunk.endLine}\n${options.voiceRules ?? ''}\n${options.venueProfile ? `Venue profile ${options.venue} (opt-in; citation-form suggestions only):\n${options.venueProfile}\n` : ''}Dictionary candidates (propose the correct spelling, or return none if a legitimate name/term):\n${JSON.stringify(hspell)}\n${chunk.text}`]) as { changes: Change[] };
  let candidates = Array.isArray(raw) ? raw : raw.changes;
  const kept: Change[] = [];
  for (const candidate of candidates) {
    // A convention suggestion is the author's call (never auto-applied), so it never sits below medium risk.
    const meaningRisk = candidate.suggestion === true && candidate.meaningRisk === 'low' ? 'medium' : candidate.meaningRisk;
    kept.push({ ...candidate, meaningRisk });
  }
  return kept;
}

// A venue profile is the project's own file when it has one, else the profile bundled in the plugin
// (<plugin>/venues/<slug>.md). The project file always wins. The slug becomes a file name, so a slug
// with a path separator or '..' resolves to nothing instead of leaving the venues folders.
export function resolveVenueProfile(slug: string | undefined, project: string, root: string): string {
  if (!slug || slug.trim() !== slug || /[\\/]/.test(slug) || slug.includes('..')) return '';
  const candidates = [project ? join(project, '.academic-helper', 'venues', `${slug}.md`) : '', root ? join(root, 'venues', `${slug}.md`) : ''];
  for (const path of candidates) if (path && existsSync(path)) return readFileSync(path, 'utf8');
  return '';
}

export async function runProofread(options: RunProofreadOptions): Promise<ProofreadResult> {
  const project = options.projectDir ?? process.env.CLAUDE_PROJECT_DIR ?? '';
  return endRunOnError(options.runId, 'proofread', () => proofreadRun(options), project || undefined);
}

async function proofreadRun(options: RunProofreadOptions): Promise<ProofreadResult> {
  const root = options.article ? pluginRoot() : '';
  const outDir = resolve(options.out ?? '.'); mkdirSync(outDir, { recursive: true });
  const project = options.projectDir ?? process.env.CLAUDE_PROJECT_DIR ?? '';
  const article = options.article ? resolve(options.article) : '';
  const content = article ? readFileSync(article, 'utf8') : '';
  const numbered = Array.isArray(options.chunks) ? numberedChunks(options.chunks) : [];
  const chunks = numbered.length ? numbered : content ? JSON.parse(await pythonCommand([join(root, 'scripts/chunk-article.py'), '--input', article, '--numbered'])) as Chunk[] : Array.from({ length: typeof options.chunks === 'number' ? options.chunks : 0 }, (_, index) => ({ id: `chunk-${index}`, index, startLine: index + 1, endLine: index + 1, text: `L${index + 1}\tx` }));
  const budget = new Budget(options.runId, budgetFor('proofread'));
  const act = project || undefined;
  startRunOnce(options.runId, 'proofread', act);
  const stepStart = (step: string): void => emit(options.runId, 'proofread', 'step_start', { step }, act);
  const stepEnd = (step: string): void => emit(options.runId, 'proofread', 'step_end', { step }, act);
  const voiceData = options.dataDir ?? process.env.CLAUDE_PLUGIN_DATA ?? '';
  const voiceProject = options.projectDir ?? process.env.CLAUDE_PROJECT_DIR ?? '';
  let deterministic: Change[] = [];
  if (article) {
    const termsPath = join(options.projectDir ?? process.env.CLAUDE_PROJECT_DIR ?? '', '.academic-helper', 'terms.json');
    const stylesPath = ownVoiceFile(voiceProject, voiceData, 'style-words.json');
    const actualStyles = stylesPath ?? join(outDir, '.empty-style-words.json');
    const actualTerms = existsSync(termsPath) ? termsPath : join(outDir, '.empty-terms.json');
    if (actualStyles !== stylesPath) writeFileSync(actualStyles, JSON.stringify({}));
    if (actualTerms !== termsPath) writeFileSync(actualTerms, JSON.stringify({}));
    const tempText = join(outDir, '.proofread-input.md'); writeFileSync(tempText, content);
    const result = await pythonCommand([join(root, 'scripts/must-catch.py'), '--text', tempText, '--style-words', actualStyles, '--terms', actualTerms, '--hspell', '--json']);
    deterministic = (JSON.parse(result) as { changes: Change[] }).changes;
  }
  if (stubs.mustCatch) deterministic = await stubs.mustCatch();
  const voicePath = ownVoiceFile(voiceProject, voiceData, 'rules.md');
  const voiceRules = options.voiceRules ?? (voicePath ? readFileSync(voicePath, 'utf8') : '');
  const venueProfile = resolveVenueProfile(options.venue, project, root);
  const stageOptions = { ...options, voiceRules, venueProfile };
  const hspell = deterministic.filter((change) => change.class === 'typo' && change.after === null);
  const paidPath = join(outDir, '.proofread-paid.jsonl');
  const paid = paidReplies(paidPath);
  const missing: string[] = [];
  let limit = '';
  /** At the dollar limit the rest of the run goes on with what is paid for, and the files name what is missing. */
  const orMissing = async <T>(what: string, fallback: T, call: () => Promise<T>): Promise<T> => {
    try { return await call(); } catch (error) {
      if (!atLimit(error)) throw error;
      limit = error.message; missing.push(what);
      return fallback;
    }
  };
  stepStart('find');
  const found = options.only === 'editorial' ? [] : await mapLimit(chunks, routeFor('proofread.find').concurrency, (chunk) => orMissing(`not proofread: lines ${chunk.startLine}-${chunk.endLine}`, [], () => find(chunk, stageOptions, budget, hspell.filter((item) => item.line >= chunk.startLine && item.line <= chunk.endLine), paid)));
  stepEnd('find');
  let candidates = found.flat().filter((change) => {
    if (options.only === 'mechanical') return ['typo','punctuation','typography','names_terms','style_words'].includes(change.class);
    if (options.only === 'language') return !['typo','punctuation','typography','names_terms','style_words'].includes(change.class);
    return true;
  });
  // A dictionary miss is a prompt for the finder, not a correction. Prefer a
  // non-null finder correction covering that token; otherwise retain the flag.
  deterministic = deterministic.map((miss) => {
    if (miss.after !== null || miss.class !== 'typo' || miss.mustCatch === false) return miss;
    const correction = candidates.find((candidate) => candidate.line === miss.line && candidate.after !== null && (candidate.before.includes(miss.before) || miss.before.includes(candidate.before)));
    return correction ? { ...correction, id: miss.id, mustCatch: true, status: 'must-catch+finder' } : miss;
  });
  candidates = candidates.map((candidate) => hspell.some((miss) => miss.line === candidate.line && candidate.after !== null && (candidate.before.includes(miss.before) || miss.before.includes(candidate.before)))
    ? { ...candidate, status: 'superseded-by-must-catch', applied: false, skipReason: 'superseded-by-must-catch' }
    : candidate);
  // Explicit terminology and other deterministic corrections win on an
  // overlapping source span; record the finder as superseded for the report.
  candidates = candidates.map((candidate) => {
    const winner = deterministic.find((fixed) => fixed.after !== null && fixed.mustCatch !== false && fixed.line === candidate.line && (fixed.before.includes(candidate.before) || candidate.before.includes(fixed.before)));
    return winner ? { ...candidate, status: 'superseded-by-must-catch', applied: false, skipReason: 'superseded-by-must-catch' } : candidate;
  });
  const verifiable = candidates.filter((change) => change.status !== 'triaged-out' && change.status !== 'superseded-by-must-catch' && (change.meaningRisk === 'low' || (change.meaningRisk === 'medium' && change.class === 'wrong_word')));
  stepStart('verify');
  const byChunk = chunks.map((chunk) => ({ chunk, changes: verifiable.filter((change) => change.line >= chunk.startLine && change.line <= chunk.endLine) }));
  const verified = await mapLimit(byChunk.filter((group) => group.changes.length > 0), routeFor('proofread.verify').concurrency, async ({ chunk, changes }) => {
    return await orMissing(`suggestions left unverified and not applied: lines ${chunk.startLine}-${chunk.endLine}`, [], async () => {
    let verdictPromise: Promise<Map<string, Verdict['verdict']>> | undefined;
    const getVerdicts = (): Promise<Map<string, Verdict['verdict']>> => {
      verdictPromise ??= (async () => {
        const request = `${prompt('proofread-verify.md')}\nChunk:\n${chunk.text}\nChanges:\n${JSON.stringify(changes)}`;
        const result = stubs.verify ? await stubs.verify(changes) : await paid(request, () => sized('verify', changes.length, async (maxOutputTokens) => (await judge({ step: 'proofread.verify', prompt: request, schema: verifySchema, runId: options.runId, finderProvider: 'gemini', budget, maxOutputTokens })).json), (value) => validVerdicts(value, changes)) as { verdicts: Verdict[] };
        const verdicts = Array.isArray(result) ? result : result?.verdicts ?? [];
        const map = new Map(verdicts.map((value) => [value.id, value.verdict]));
        if (changes.some((change) => !map.has(change.id))) throw new Error(`ERROR proofread.verify: missing verdict in ${chunk.id}`);
        return map;
      })();
      return verdictPromise;
    };
    return await Promise.all(changes.map(async (change) => {
      const answer = (await getVerdicts()).get(change.id) ?? 'ERROR';
      if (!['uphold', 'refute'].includes(answer)) throw new Error(`ERROR proofread.verify: invalid verdict for ${change.id}`);
      return { ...change, status: answer === 'refute' ? 'refuted' : 'verified' };
    }));
    });
  });
  stepEnd('verify');
  const statusMap = new Map(verified.flat().map((change) => [change.id, change]));
  const all: Change[] = [...deterministic.map((change) => ({ ...change, status: change.status ?? (change.after === null ? 'flag' : change.mustCatch === false ? 'suggestion' : 'must-catch'), applied: change.after !== null && change.mustCatch !== false })), ...candidates.map((change) => statusMap.get(change.id) ?? { ...change, status: 'unverified' })];
  const editorialChecksPath = join(root, 'skills', 'write', 'references', 'editorial-checks.md');
  const editorialChecks = article && existsSync(editorialChecksPath) ? readFileSync(editorialChecksPath, 'utf8') : '';
  stepStart('memo');
  // The editorial memo is its own pass: --only mechanical|language skips it (it was always billed).
  let memo: string;
  try {
    memo = options.only && options.only !== 'editorial' ? '' : stubs.memo ? await stubs.memo() : await (async () => {
      const system = prompt('proofread-memo.md');
      const parts = [`Global editorial checks (always apply):\n${editorialChecks}\n\nOptional additive venue profile${options.venue ? ` (${options.venue})` : ''}:\n${venueProfile || 'None available.'}\n\nArticle:\n${content}`];
      return await paid([system, parts], () => sized('memo', 0, async (maxOutputTokens) => (await callGemini({ step: 'proofread.memo', system, parts, runId: options.runId, budget, maxOutputTokens })).text), (value) => typeof value === 'string' && value.trim() !== '');
    })();
  } catch (error) {
    // The changes are already paid for: at the limit only the memo is missing, and the files say so.
    if (!atLimit(error)) throw error;
    limit = error.message; missing.push('the editorial memo');
    memo = `The editorial memo was not written: ${error.message}`;
    process.stderr.write(`warning: ${memo}\n`);
  }
  stepEnd('memo');
  const incomplete = missing.length ? `Incomplete, the dollar limit was reached (${limit}). Missing: ${missing.join('; ')}. Run the same command with the same --out again to finish; what is done is not paid for again.` : undefined;
  if (incomplete) process.stderr.write(`warning: ${incomplete}\n`);
  stepStart('apply');
  let proofed = content;
  const changesPath = join(outDir, 'changes.json'); const proofedPath = join(outDir, 'proofed.md'); const reportPath = join(outDir, 'report.md'); const memoPath = join(outDir, 'memo.md');
  const contract = all.map(contractChange);
  writeFileSync(changesPath, JSON.stringify({ stage: 'language', changes: contract }, null, 2));
  if (article) await pythonCommand([join(root, 'scripts/gate.py'), 'changes-schema', changesPath, '--json']);
  if (article) {
    const candidateContract = contract.filter((change) => !change.mustCatch);
    if (candidateContract.length) {
      const guardInput = join(outDir, '.proofread-before-guard.json'); const guardOutput = join(outDir, '.proofread-after-guard.json');
      writeFileSync(guardInput, JSON.stringify({ stage: 'language', changes: candidateContract }));
      const guardedText = await pythonCommand([join(root, 'scripts/citation-guard.py'), '--changes', guardInput, '--proof-base', article, '--json']);
      writeFileSync(guardOutput, guardedText);
      const guarded = (JSON.parse(guardedText) as { changes: ContractChange[] }).changes;
      const guardedById = new Map(guarded.map((change) => [change.change_id, change]));
      for (let index = 0; index < all.length; index += 1) {
        const guardedChange = guardedById.get(contract[index]!.change_id);
        if (guardedChange?.skipReason === 'citation-guard') all[index] = { ...all[index]!, status: 'protected-span', applied: false, skipReason: 'citation-guard' };
      }
    }
    writeFileSync(proofedPath, content);
    const applicable = all.filter((change) => (change.mustCatch || change.status === 'verified') && change.meaningRisk === 'low' && change.after !== null).map(contractChange);
    const applyPath = join(outDir, '.proofread-applicable.json'); writeFileSync(applyPath, JSON.stringify({ stage: 'language', changes: applicable }));
    if (applicable.length) {
      const appliedText = await pythonCommand([join(root, 'scripts/apply-changes.py'), '--changes', applyPath, '--proof-base', article, '--output', proofedPath, '--json']);
      const applied = (JSON.parse(appliedText) as { changes: ContractChange[] }).changes;
      const appliedById = new Map(applied.map((change) => [change.change_id, change]));
      for (let index = 0; index < all.length; index += 1) {
        const change = all[index]!;
        const outcome = appliedById.get(contract[index]!.change_id);
        if (outcome) all[index] = { ...change, applied: outcome.applied, skipReason: outcome.skipReason ?? undefined };
      }
      proofed = readFileSync(proofedPath, 'utf8');
    }
    const finalContract = all.map(contractChange);
    writeFileSync(changesPath, JSON.stringify({ stage: 'language', changes: finalContract }, null, 2));
    if (article.toLowerCase().endsWith('.docx')) {
      const finalTextPath = join(outDir, '.proofread-final-text.txt'); writeFileSync(finalTextPath, proofed);
      await pythonCommand([join(root, 'scripts/build-tracked-docx.py'), '--original', article, '--final-text', finalTextPath, '--changes', changesPath, '--output', join(outDir, 'proofed.docx')]);
    }
  } else writeFileSync(proofedPath, proofed);
  writeFileSync(memoPath, memo);
  writeFileSync(reportPath, `# Proofread report\n\n${incomplete ? `${incomplete}\n\n` : ''}${memo}\n\n${all.length} changes found; ${all.filter((change) => change.status === 'refuted').length} refuted and retained.\n`);
  stepEnd('apply');
  if (!incomplete) rmSync(paidPath, { force: true });
  emit(options.runId, 'proofread', 'run_end', { exit: incomplete ? 'CAP_REACHED' : 'OK' }, act);
  return { changes: all, memo, proofed, report: reportPath, ...(incomplete ? { incomplete } : {}) };
}
