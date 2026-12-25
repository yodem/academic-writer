import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { hostname } from 'node:os';
import { join } from 'node:path';
import { dataDir, projectDir } from './paths.ts';
import { inWork, isWork, makeWorkFolder, runFolderOf } from './work-files.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };

export type Usage = { in: number; out: number };
export class AwError extends Error {
  readonly code: 'ERROR' | 'CAP_REACHED';
  readonly step: string;
  constructor(code: 'ERROR' | 'CAP_REACHED', step: string, reason: string) { super(`${code} ${step}: ${reason}`); this.code = code; this.step = step; }
}
export type LedgerRow = { run_id: string; step: string; provider: string; model: string; input_tokens: number; output_tokens: number; cost_usd: number | null; latency_ms: number; exit: 'OK' | 'ERROR' | 'CAP_REACHED'; same_family: boolean };
const runDir = (runId: string, project: string = projectDir()): string => runFolderOf(project, runId);
/** Append one row on a line of its own: a row written after a cut line would otherwise be lost with it. */
export function appendLine(path: string, row: unknown): void {
  if (isWork(path)) inWork(path);
  const cut = existsSync(path) && !/(^|\n)$/.test(readFileSync(path, 'utf8'));
  appendFileSync(path, `${cut ? '\n' : ''}${JSON.stringify(row)}\n`, 'utf8');
}
const warned = new Set<string>();
/** The rows of a ledger file. A line that cannot be read is left out and named on stderr, since a total over these rows may then be too low. */
export function jsonLines<T>(path: string): T[] {
  if (!existsSync(path)) return [];
  let bad = 0;
  const rows = readFileSync(path, 'utf8').split('\n').flatMap((line) => { try { return line ? [JSON.parse(line) as T] : []; } catch { bad += 1; return []; } });
  if (bad && !warned.has(`${path}:${bad}`)) {
    warned.add(`${path}:${bad}`);
    process.stderr.write(`warning: ${path} has ${bad} unreadable line(s), left out; the spent or set aside amount of this run may be higher than counted\n`);
  }
  return rows;
}
export function appendLedger(row: LedgerRow): void {
  dataDir();
  const dir = makeWorkFolder(runDir(row.run_id));
  appendLine(join(dir, 'usage.jsonl'), row);
}

type Price = { from: string; inputUsdPerMTok: number; outputUsdPerMTok: number };
const prices = thresholds.prices as unknown as Record<string, Price[] | string>;
/** Dollars for a usage on a date (YYYY-MM-DD, default today UTC). A model with no price is an error, never 0. */
export function usdFor(model: string, usage: Usage, date: string = new Date().toISOString().slice(0, 10)): number {
  const rows = model.startsWith('_') ? undefined : prices[model];
  const row = Array.isArray(rows) ? rows.filter((r) => r.from <= date).sort((a, b) => a.from.localeCompare(b.from)).pop() : undefined;
  if (!row) throw new AwError('ERROR', 'price', `no price for model ${model} on ${date}; priced models: ${Object.keys(prices).filter((k) => !k.startsWith('_')).join(', ')} (add a row under prices in thresholds.json)`);
  return (usage.in * row.inputUsdPerMTok + usage.out * row.outputUsdPerMTok) / 1_000_000;
}

export type Pipeline = keyof typeof thresholds.budget;
export function pipelineFor(step: string): Pipeline {
  if (step.startsWith('proofread.')) return 'proofread';
  if (step === 'voice.moves') return 'voiceMoves';
  if (step === 'revise.classify') return 'revise';
  if (step.startsWith('review.')) return 'review';
  return 'write';
}
/** proofread, write and review (all its reviewers together) add up over every command of a run id; the one-call budgets reuse fixed run ids, so they count one command only. */
const CUMULATIVE: Pipeline[] = ['proofread', 'write', 'review'];

const historyPrices = thresholds.historyPrices as unknown as Record<string, Omit<Price, 'from'> | string>;
/** The date whose prices old rows are counted at: they were written before the 2027 rise. */
const OLD_ROW_DATE = '2026-12-31';
/** Dollars for a Gemini ledger row that carries no cost. It is history, so it is never refused: an old `gemini/` prefix is dropped, a retired model has its price under historyPrices, and a model with no price at all counts at the highest listed one. */
function oldRowUsd(row: LedgerRow): number {
  const model = row.model.replace(/^gemini\//, '');
  const usage = { in: row.input_tokens, out: row.output_tokens };
  const retired = Object.hasOwn(historyPrices, model) ? historyPrices[model] : undefined;
  if (typeof retired === 'object') return (usage.in * retired.inputUsdPerMTok + usage.out * retired.outputUsdPerMTok) / 1_000_000;
  try { return usdFor(model, usage, OLD_ROW_DATE); } catch (error) {
    if (!(error instanceof AwError)) throw error;
    if (!warned.has(`price:${model}`)) {
      warned.add(`price:${model}`);
      process.stderr.write(`warning: no price for ${model} on old ledger rows of run ${row.run_id}; they are counted at the highest listed price\n`);
    }
    const listed = Object.keys(prices).filter((k) => !k.startsWith('_'));
    return Math.max(...listed.map((k) => usdFor(k, usage, OLD_ROW_DATE)));
  }
}

type Charge = { id: string; pipeline: Pipeline; usd: number };
const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
function isCharge(row: unknown): row is Charge {
  const c = row as Partial<Charge> | null;
  return typeof c?.id === 'string' && Object.hasOwn(thresholds.budget, String(c.pipeline)) && isAmount(c.usd);
}
function leftOut(path: string): void {
  if (warned.has(`row:${path}`)) return;
  warned.add(`row:${path}`);
  process.stderr.write(`warning: ${path} has a row that is not a valid charge, left out; the spent or set aside amount of this run may be higher than counted\n`);
}
/** What a run has spent or set aside: the last charge of each request, plus Gemini ledger rows that carry no cost (written before costs were recorded, or by a rolled-back version). */
function spentUsd(runId: string, pipeline: Pipeline, project?: string): number {
  const charges = new Map<string, number>();
  const chargesPath = join(runDir(runId, project), 'charges.jsonl');
  // A row that is not a whole charge is left out: adding it could make the total no number, or lower, and no limit would hold.
  for (const c of jsonLines<unknown>(chargesPath)) {
    if (!isCharge(c)) leftOut(chargesPath);
    else if (c.pipeline === pipeline) charges.set(c.id, c.usd);
  }
  let total = [...charges.values()].reduce((a, b) => a + b, 0);
  const usagePath = join(runDir(runId, project), 'usage.jsonl');
  for (const row of jsonLines<LedgerRow | null>(usagePath)) {
    if (row?.provider !== 'gemini' || row.cost_usd !== null || pipelineFor(row.step) !== pipeline) continue;
    if (isAmount(row.input_tokens) && isAmount(row.output_tokens)) total += oldRowUsd(row);
    else leftOut(usagePath);
  }
  return total;
}
type Owner = { pid: number; host: string; token: string };
function lockOwner(lock: string): Owner | undefined {
  try {
    const owner = JSON.parse(readFileSync(join(lock, 'owner'), 'utf8')) as Partial<Owner> | null;
    if (Number.isInteger(owner?.pid) && owner!.pid! > 0 && typeof owner!.host === 'string' && /^[\w-]+$/.test(String(owner!.token))) return owner as Owner;
  } catch { /* no owner to read */ }
  return undefined;
}
function alive(pid: number): boolean {
  try { process.kill(pid, 0); return true; } catch (error) { return (error as NodeJS.ErrnoException).code !== 'ESRCH'; }
}
/** Move a lock whose owner is gone out of the way; on another host, or with no owner written, only a very old one.
 * The new name belongs to that owner and the folder is never empty, so a second taker cannot rename a newer lock onto it. */
function takeOverLock(lock: string): void {
  try {
    const owner = lockOwner(lock);
    const age = Date.now() - statSync(lock).mtimeMs;
    // the lock is never held across an await, so one with this process id was left by an earlier process
    const gone = owner?.host === hostname() ? owner.pid === process.pid || !alive(owner.pid) : age > thresholds.reservation.lockForeignStaleMs;
    if (!gone) return;
    const aside = `${lock}.stale-${owner?.token ?? Math.trunc(statSync(lock).mtimeMs)}`;
    renameSync(lock, aside);
    if (!owner) writeFileSync(join(aside, 'taken'), '');
  } catch { /* released or taken meanwhile */ }
}
/** One writer at a time per run, across processes too. */
function withRunLock<T>(runId: string, work: () => T, project?: string): T {
  const lock = inWork(join(makeWorkFolder(runDir(runId, project)), 'charges.lock'));
  const token = randomUUID();
  const deadline = Date.now() + thresholds.reservation.lockWaitMs;
  for (;;) {
    try { mkdirSync(lock); break; } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
      takeOverLock(lock);
      if (Date.now() > deadline) throw new AwError('ERROR', 'budget', `cannot lock the charges of run ${runId}: remove ${lock}`);
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 20);
    }
  }
  try {
    writeFileSync(join(lock, 'owner'), JSON.stringify({ pid: process.pid, host: hostname(), token }));
    return work();
  } finally {
    // only our own lock; a failure here must not hide what the work returned or threw
    try { if (lockOwner(lock)?.token === token) rmSync(lock, { recursive: true, force: true, maxRetries: 3 }); } catch { /* left for the next taker */ }
  }
}

export type Reservation = { usd: number; settle(actualUsd: number): void };
export class Budget {
  private tokens = 0;
  private usd = 0;
  private readonly held = new Map<string, number>();
  private readonly runId: string;
  private readonly caps: { maxTokens: number; maxUsd?: number };
  private readonly project?: string;
  /** `project` is where the run's charges are kept; without it, the --project-dir of this command. */
  constructor(runId: string, caps: { maxTokens: number; maxUsd?: number }, project?: string) { this.runId = runId; this.caps = caps; this.project = project; }
  /** The dollar limit; AW_MAX_USD is the author's way to raise (or lower) it for one command. */
  private capUsd(): number | undefined {
    const env = Number((process.env.AW_MAX_USD ?? '').trim() || NaN);
    return Number.isFinite(env) && env >= 0 ? env : this.caps.maxUsd;
  }
  /** Set aside the largest possible charge of one request, or refuse it. Call settle() only when usage came back. */
  reserve(usd: number, step: string): Reservation {
    const pipeline = pipelineFor(step);
    return this.locked(pipeline, () => {
      this.checkTokens(step);
      const cap = this.capUsd();
      const spent = this.spent(pipeline);
      if (cap !== undefined && spent + usd > cap + 1e-9) {
        throw new AwError('CAP_REACHED', step, `dollar limit budget.${pipeline}.maxUsd = $${cap} reached for run ${this.runId}: $${spent.toFixed(4)} already spent or set aside, this request may cost up to $${usd.toFixed(4)}. To raise the limit (the author's decision), set AW_MAX_USD=<dollars> for this command`);
      }
      return this.take(usd, pipeline);
    });
  }
  /** Set aside all that is left of the run's limit, looked at and taken under one lock. null: nothing is left; undefined: no limit applies. */
  reserveRemaining(step: string): Reservation | null | undefined {
    const pipeline = pipelineFor(step);
    const cap = this.capUsd();
    if (cap === undefined) return undefined;
    return this.locked(pipeline, () => {
      this.checkTokens(step);
      const left = cap - this.spent(pipeline);
      return left > 0 ? this.take(left, pipeline) : null;
    });
  }
  private locked<T>(pipeline: Pipeline, work: () => T): T {
    return CUMULATIVE.includes(pipeline) ? withRunLock(this.runId, work, this.project) : work();
  }
  private spent(pipeline: Pipeline): number {
    return CUMULATIVE.includes(pipeline) ? spentUsd(this.runId, pipeline, this.project) : [...this.held.values()].reduce((a, b) => a + b, 0);
  }
  /** Record a reservation; only inside locked(). */
  private take(usd: number, pipeline: Pipeline): Reservation {
    const id = randomUUID();
    const record = (amount: number): void => {
      this.held.set(id, amount);
      if (CUMULATIVE.includes(pipeline)) appendLine(join(runDir(this.runId, this.project), 'charges.jsonl'), { id, pipeline, usd: amount });
    };
    record(usd);
    return { usd, settle: (actualUsd: number) => this.locked(pipeline, () => record(actualUsd)) };
  }
  /** Refuse a request before it is sent once the answers so far are over the token limit. */
  checkTokens(step: string): void {
    if (this.tokens > this.caps.maxTokens) throw new AwError('CAP_REACHED', step, `token limit of ${this.caps.maxTokens} exceeded for ${this.runId}`);
  }
  /** Count an answer that arrived. It throws over a limit, but the answer is paid: the caller still uses it. */
  charge(usage: Usage, costUsd = 0, step: string = 'write.draft'): void {
    this.tokens += usage.in + usage.out;
    this.usd += costUsd;
    const cap = this.capUsd();
    this.checkTokens(step);
    if (cap !== undefined && this.usd > cap + 1e-9) throw new AwError('CAP_REACHED', step, `dollar limit of $${cap} exceeded for ${this.runId}; set AW_MAX_USD=<dollars> to raise it`);
  }
}
export function budgetFor(pipeline: Pipeline): { maxTokens: number; maxUsd: number } {
  return thresholds.budget[pipeline];
}
