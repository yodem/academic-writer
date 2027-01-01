import { mock, test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { hostname, tmpdir } from 'node:os';
import { join } from 'node:path';
import { appendLedger, appendLine, Budget, budgetFor, usdFor } from '../src/ledger.ts';
import { callGemini, __setTransport } from '../src/gemini.ts';
import { setPathArguments } from '../src/paths.ts';
import { routeFor, stepIds } from '../src/routing.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };

const temp = mkdtempSync(join(tmpdir(), 'aw-price-'));
setPathArguments(['--data-dir', temp, '--project-dir', temp]);
process.env.GOOGLE_API_KEY = 'test-key';
delete process.env.AW_MAX_USD;

const rows = (runId: string): Array<{ cost_usd: number; exit: string }> => readFileSync(join(temp, '.academic-helper', 'runs', runId, 'usage.jsonl'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
const ask = (runId: string, extra: object = {}) => callGemini({ step: 'write.draft', system: '', parts: ['x'], runId, ...extra });
const reply = (usage: { in: number; out: number }, finishReason = 'STOP') => async () => ({ text: 'x', finishReason, usage });
/** Leave exactly `usd` of the write limit unspent. */
const leave = (runId: string, usd: number): void => { new Budget(runId, budgetFor('write')).reserve(budgetFor('write').maxUsd - usd, 'write.draft'); };

/** For a test whose sums hold at one tariff: the price date is fixed, so the next price row does not break it. */
const atPrice = (day: string, work: () => Promise<void>) => async (): Promise<void> => {
  mock.timers.enable({ apis: ['Date'], now: Date.parse(`${day}T00:00:00Z`) });
  try { await work(); } finally { mock.timers.reset(); }
};

test('the price changes on 2027-01-01', () => {
  const million = { in: 1_000_000, out: 1_000_000 };
  assert.equal(usdFor('gemini-3.8-flash', million, '2026-12-31'), 4.5);
  assert.equal(usdFor('gemini-3.8-flash', million, '2027-01-01'), 9);
  assert.equal(usdFor('gemini-3.8-flash', { in: 0, out: 0 }, '2027-01-01'), 0);
});

test('an unknown model or date is an error, not 0', () => {
  assert.throws(() => usdFor('gemini-9', { in: 1, out: 1 }), /no price for model gemini-9/);
  assert.throws(() => usdFor('gemini-3.8-flash', { in: 1, out: 1 }, '2020-01-01'), /no price/);
});

test('a request with an unknown price is not sent', async () => {
  let sent = 0;
  __setTransport(async () => { sent += 1; return { text: 'x', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  await assert.rejects(ask('unknown', { model: 'gemini-9' }), /no price/);
  assert.equal(sent, 0);
  assert.equal(rows('unknown')[0]!.cost_usd, 0);
});

test('one cent over the $3 limit is refused; exactly $3 is allowed', () => {
  const budget = new Budget('cent', budgetFor('write'));
  budget.reserve(2.5, 'write.draft');
  assert.throws(() => budget.reserve(0.51, 'write.draft'), /CAP_REACHED.*budget\.write\.maxUsd = \$3.*AW_MAX_USD/);
  budget.reserve(0.5, 'write.draft');
});

test('AW_MAX_USD raises the limit', () => {
  const budget = new Budget('raise', budgetFor('write'));
  process.env.AW_MAX_USD = '4';
  try { budget.reserve(3.5, 'write.draft'); } finally { delete process.env.AW_MAX_USD; }
});

test('returned usage replaces the reservation and is written to the ledger', async () => {
  __setTransport(reply({ in: 1000, out: 500 }));
  await ask('usage');
  const cost = usdFor('gemini-3.8-flash', { in: 1000, out: 500 });
  assert.equal(rows('usage')[0]!.cost_usd, cost);
  assert.doesNotThrow(() => new Budget('usage', budgetFor('write')).reserve(3 - cost, 'write.draft'));
});

test('zero or missing usage and a failed request keep the reservation, also for a retry', async () => {
  __setTransport(reply({ in: 0, out: 0 }));
  await ask('zero');
  __setTransport(async () => { throw new Error('network'); });
  await assert.rejects(ask('zero'), /network/);
  const [first, second] = rows('zero');
  assert.ok(first!.cost_usd > 0.03);
  assert.equal(second!.cost_usd, first!.cost_usd);
  assert.throws(() => new Budget('zero', budgetFor('write')).reserve(3 - first!.cost_usd, 'write.draft'), /CAP_REACHED/);
});

test('a truncated reply is refused and its usage is still charged', async () => {
  __setTransport(reply({ in: 10, out: 16384 }, 'MAX_TOKENS'));
  await assert.rejects(ask('cut'), /MAX_TOKENS.*maxOutputTokens=16384/);
  assert.equal(rows('cut')[0]!.cost_usd, usdFor('gemini-3.8-flash', { in: 10, out: 16384 }));
});

test('concurrent requests cannot both take the last money: they go one after another', atPrice('2026-12-22', async () => {
  let open = 0;
  let most = 0;
  __setTransport(async () => { open += 1; most = Math.max(most, open); await new Promise((r) => setTimeout(r, 10)); open -= 1; return { text: 'x', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  leave('both', 0.1);
  await Promise.all([ask('both'), ask('both'), ask('both'), ask('both')]);
  assert.equal(most, 1);
}));

test('when the requests in flight keep the money, the waiting ones are refused and not sent', atPrice('2026-12-22', async () => {
  let sent = 0;
  __setTransport(async () => { sent += 1; await new Promise((r) => setTimeout(r, 10)); return { text: 'x', finishReason: 'STOP', usage: { in: 0, out: 0 } }; });
  leave('kept', 0.1);
  const results = await Promise.allSettled([ask('kept'), ask('kept'), ask('kept')]);
  assert.equal(results.filter((r) => r.status === 'fulfilled').length, 1);
  assert.equal(sent, 1);
  assert.ok(rows('kept').some((r) => r.exit === 'CAP_REACHED' && r.cost_usd === 0));
}));

test('large Hebrew sources in parallel pass at the 2027 price', async () => {
  mock.timers.enable({ apis: ['Date'], now: Date.parse('2027-01-02T00:00:00Z') });
  try {
    const text = 'ש'.repeat(250_000); // 500 KB
    __setTransport(reply({ in: 125_000, out: 20_000 }), async () => 125_000);
    const extract = (runId: string, source: string) => callGemini({ step: 'evidence.extract', system: '', parts: [source], runId });
    await Promise.all([1, 2, 3, 4].map(() => extract('parallel', text)));
    __setTransport(reply({ in: 681_469, out: 20_000 }), async () => 681_469);
    await extract('large', text.repeat(4)); // 2 MB, over the limit at one token per byte
  } finally { mock.timers.reset(); }
});

test('without a token count the byte bound applies', async () => {
  __setTransport(reply({ in: 1, out: 1 }), async () => { throw new Error('count failed'); });
  await assert.rejects(ask('nocount', { parts: ['x'.repeat(5_000_000)] }), /CAP_REACHED/);
});

test('every output limit is above the output measured for its step', () => {
  const measured: Record<string, number> = { 'evidence.extract': 25264, ocr: 19762, edit: 5412, 'write.draft': 4231, 'revise.classify': 2366, 'write.synthesize': 1502, 'voice.moves': 587 };
  for (const step of stepIds) assert.ok(routeFor(step).maxOutputTokens > (measured[step] ?? 25264), step);
});

test('costless rows of an older or rolled-back version still count', () => {
  appendLedger({ run_id: 'old', step: 'write.draft', provider: 'gemini', model: 'gemini-3.8-flash', input_tokens: 0, output_tokens: 1_000_000, cost_usd: null, latency_ms: 0, exit: 'OK', same_family: false });
  assert.throws(() => new Budget('old', budgetFor('write')).reserve(0.01, 'write.draft'), /CAP_REACHED/);
  // proofread has its own limit under the same run id
  new Budget('old', budgetFor('proofread')).reserve(0.1, 'proofread.find');
});

test('the one-call budgets do not add up across runs of a fixed run id', () => {
  new Budget('voice-moves', budgetFor('voiceMoves')).reserve(0.09, 'voice.moves');
  new Budget('voice-moves', budgetFor('voiceMoves')).reserve(0.09, 'voice.moves');
  assert.equal(existsSync(join(temp, '.academic-helper', 'runs', 'voice-moves', 'charges.jsonl')), false);
});

test('a token count that never answers is given up and the byte bound applies', async () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    __setTransport(reply({ in: 1, out: 1 }), () => new Promise(() => {}));
    const call = ask('stalled', { parts: ['x'.repeat(5_000_000)] });
    mock.timers.tick(thresholds.reservation.countTimeoutMs);
    await assert.rejects(call, /CAP_REACHED/); // only the byte bound puts this request over the limit
  } finally { mock.timers.reset(); }
});

test('a cut line in a ledger file is named and takes no later charge with it', () => {
  const warned = mock.method(process.stderr, 'write', () => true);
  try {
    const dir = join(temp, '.academic-helper', 'runs', 'cutcharge');
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, 'charges.jsonl'), '{"id":"a","pipel');
    new Budget('cutcharge', budgetFor('write')).reserve(2, 'write.draft');
    assert.throws(() => new Budget('cutcharge', budgetFor('write')).reserve(1.5, 'write.draft'), /CAP_REACHED/);
    assert.ok(warned.mock.calls.some((c) => /charges\.jsonl.*unreadable/.test(String(c.arguments[0]))));
  } finally { warned.mock.restore(); }
});

test('old rows with a prefixed or unpriced model are counted with a notice, not refused; a new request stays blocked', atPrice('2026-12-31', async () => {
  const warned = mock.method(process.stderr, 'write', () => true);
  try {
    const old = (model: string, tokens: number): void => appendLedger({ run_id: 'legacy', step: 'write.draft', provider: 'gemini', model, input_tokens: tokens, output_tokens: tokens, cost_usd: null, latency_ms: 0, exit: 'OK', same_family: false });
    old('gemini/gemini-3.8-flash', 1000);
    old('gemini-2.5-flash', 0);
    old('gemini-2.5-flash', 1000);
    old('gemini-2.5-pro', 1000);
    const known = usdFor('gemini-3.8-flash', { in: 1000, out: 1000 });
    old('gemini-9', 1000);
    const highest = usdFor('gemini-3.1-pro-preview', { in: 1000, out: 1000 });
    const flash25 = (1000 * 0.3 + 1000 * 2.5) / 1_000_000;
    const pro25 = (1000 * 2.5 + 1000 * 15) / 1_000_000;
    const spent = known + flash25 + pro25 + highest; // only a model with no price at all counts at the highest listed one
    const budget = new Budget('legacy', budgetFor('write'));
    assert.throws(() => budget.reserve(3 - spent + 0.001, 'write.draft'), /CAP_REACHED/);
    budget.reserve(3 - spent, 'write.draft');
    const said = warned.mock.calls.map((c) => String(c.arguments[0])).join('');
    assert.match(said, /no price for gemini-9.*highest listed price/);
    assert.doesNotMatch(said, /no price for gemini-2\.5/);
    assert.doesNotMatch(said, /no price for gemini-3\.8-flash/);
    let sent = 0;
    __setTransport(async () => { sent += 1; return { text: 'x', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
    await assert.rejects(ask('legacy', { model: 'gemini-2.5-flash' }), /no price for model gemini-2\.5-flash/);
    assert.equal(sent, 0);
  } finally { warned.mock.restore(); }
}));

test('an old row is priced at the 2026 rate also after 1 January 2027', atPrice('2027-01-02', async () => {
  appendLedger({ run_id: 'old-2027', step: 'write.draft', provider: 'gemini', model: 'gemini-3.8-flash', input_tokens: 0, output_tokens: 500_000, cost_usd: null, latency_ms: 0, exit: 'OK', same_family: false });
  new Budget('old-2027', budgetFor('write')).reserve(3 - 500_000 * 3.75 / 1_000_000, 'write.draft');
}));

test('a request the API refused with 4xx costs nothing; a timeout, network error or 5xx keeps its reservation', async () => {
  const fail = (status?: number) => async (): Promise<never> => { throw Object.assign(new Error(`failed ${status ?? 'network'}`), status ? { status } : {}); };
  for (const status of [400, 401, 403, 429]) {
    __setTransport(fail(status));
    await assert.rejects(ask('refused'), new RegExp(`failed ${status}`));
  }
  assert.deepEqual(rows('refused').map((r) => r.cost_usd), [0, 0, 0, 0]);
  assert.doesNotThrow(() => new Budget('refused', budgetFor('write')).reserve(budgetFor('write').maxUsd, 'write.draft'));
  for (const status of [undefined, 408, 499, 500, 503]) {
    __setTransport(fail(status));
    await assert.rejects(ask(`unknown-${status}`), /failed/);
    assert.ok(rows(`unknown-${status}`)[0]!.cost_usd > 0.03, String(status));
  }
});

test('a broken row in a ledger file never switches the limit off', () => {
  const warned = mock.method(process.stderr, 'write', () => true);
  try {
    const dir = join(temp, '.academic-helper', 'runs', 'broken');
    mkdirSync(dir, { recursive: true });
    const good = { id: 'a', pipeline: 'write', usd: 2 };
    const bad = [null, 7, {}, { ...good, usd: 'x' }, { ...good, usd: null }, { ...good, usd: -100 }, { ...good, id: 'b', usd: -100 }, { id: 'c', pipeline: 'write' }, { id: 5, pipeline: 'write', usd: 1 }, { id: 'd', pipeline: 'nope', usd: 1 }];
    writeFileSync(join(dir, 'charges.jsonl'), [good, ...bad].map((row) => JSON.stringify(row)).join('\n') + '\n{"id":"a","pipeline":"write","usd":1e999}\n');
    for (const tokens of ['many', -1_000_000_000]) appendLine(join(dir, 'usage.jsonl'), { run_id: 'broken', step: 'write.draft', provider: 'gemini', model: 'gemini-3.8-flash', input_tokens: tokens, output_tokens: 0, cost_usd: null });
    appendLine(join(dir, 'usage.jsonl'), null);
    const budget = new Budget('broken', budgetFor('write'));
    assert.throws(() => budget.reserve(1.01, 'write.draft'), /CAP_REACHED.*\$2\.0000 already spent/);
    budget.reserve(1, 'write.draft');
    assert.ok(warned.mock.calls.some((c) => /charges\.jsonl.*left out/.test(String(c.arguments[0]))));
  } finally { warned.mock.restore(); }
});

test('the ocr phase names every Gemini model that has a price', () => {
  const phase = readFileSync(join(import.meta.dirname, '..', '..', '..', '..', 'skills', 'library', 'phases', 'ocr.md'), 'utf8');
  const flag = phase.split('\n').find((line) => line.includes('**Stronger models'))!;
  for (const model of Object.keys(thresholds.prices).filter((k) => !k.startsWith('_'))) assert.ok(flag.includes(`\`${model}\``), model);
});

/** A charges lock as another process would leave it, `ageMs` old. */
function heldLock(runId: string, owner: object, ageMs: number): string {
  const lock = join(temp, '.academic-helper', 'runs', runId, 'charges.lock');
  mkdirSync(lock, { recursive: true });
  writeFileSync(join(lock, 'owner'), JSON.stringify(owner));
  const then = new Date(Date.now() - ageMs);
  utimesSync(lock, then, then);
  return lock;
}
function shortWait(work: () => void): void {
  const limits = thresholds.reservation as { lockWaitMs: number };
  const before = limits.lockWaitMs;
  limits.lockWaitMs = 100;
  try { work(); } finally { limits.lockWaitMs = before; }
}
const reserveOnce = (runId: string) => new Budget(runId, budgetFor('write')).reserve(0.1, 'write.draft');

test('a lock whose owner still works is never taken over, however old', () => {
  const lock = heldLock('lock-live', { pid: process.ppid, host: hostname(), token: 'live' }, 3_600_000);
  shortWait(() => assert.throws(() => reserveOnce('lock-live'), /cannot lock/));
  assert.ok(existsSync(lock));
});

test('a lock of a process that is gone is taken over at once', () => {
  const lock = heldLock('lock-dead', { pid: spawnSync(process.execPath, ['-e', '']).pid, host: hostname(), token: 'dead' }, 0);
  shortWait(() => { reserveOnce('lock-dead'); });
  assert.equal(existsSync(lock), false);
});

test('a lock from another host is taken over only after a long time', () => {
  heldLock('lock-far', { pid: 1, host: `not-${hostname()}`, token: 'far' }, 0);
  shortWait(() => assert.throws(() => reserveOnce('lock-far'), /cannot lock/));
  const lock = heldLock('lock-far', { pid: 1, host: `not-${hostname()}`, token: 'far' }, thresholds.reservation.lockForeignStaleMs + 1000);
  shortWait(() => { reserveOnce('lock-far'); });
  assert.equal(existsSync(lock), false);
});

test('releasing a lock that is gone is no error and does not hide the result', () => {
  const dir = join(temp, '.academic-helper', 'runs', 'lock-gone');
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, 'charges.jsonl'), '{}\n');
  // the notice about the bad row is written while the lock is held: remove the lock there
  const warned = mock.method(process.stderr, 'write', () => { rmSync(join(dir, 'charges.lock'), { recursive: true, force: true }); return true; });
  try { assert.throws(() => new Budget('lock-gone', budgetFor('write')).reserve(4, 'write.draft'), /CAP_REACHED/); } finally { warned.mock.restore(); }
});

test('review adds up over its reviewers and commands of one run id, up to 1.50 dollars', () => {
  new Budget('reviewers', budgetFor('review')).reserve(1, 'review.logic');
  assert.throws(() => new Budget('reviewers', budgetFor('review')).reserve(0.51, 'review.check'), /CAP_REACHED.*budget\.review\.maxUsd = \$1\.5/);
  new Budget('reviewers', budgetFor('review')).reserve(0.5, 'review.hebrew');
});
