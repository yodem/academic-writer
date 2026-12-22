import { mock, test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setPathArguments } from '../src/paths.ts';
import { __setTransport } from '../src/gemini.ts';
import { ocrDocument, exitCodeFor, countGeminiOcr, pageSet } from '../src/ocr.ts';

const root = mkdtempSync(join(tmpdir(), 'aw-ocr-gate-'));
setPathArguments(['--data-dir', root, '--project-dir', root]);
process.env.GOOGLE_API_KEY = 'test-key';

function scans(name: string, n: number): string {
  const dir = join(root, name); mkdirSync(dir, { recursive: true });
  for (let i = 1; i <= n; i++) writeFileSync(join(dir, `p${String(i).padStart(2, '0')}.png`), Buffer.from('image'));
  return dir;
}
function stub(): { calls: number } {
  const state = { calls: 0 };
  __setTransport(async () => { state.calls += 1; return { text: JSON.stringify([{ page_number: 1, text: 'text', is_born_digital: false, confidence: 'high' }]), finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  return state;
}

test('ocr gate stops Gemini past the cap and exits 4', async () => {
  process.env.AW_OCR_GEMINI_CAP = '2';
  try {
    const state = stub();
    const out = await ocrDocument({ input: scans('cap', 5), language: 'en', runId: 'gate-cap', engine: 'gemini' });
    assert.equal(state.calls, 2);
    assert.deepEqual(out.pages.map((p) => p.text), ['text', 'text', '', '', '']);
    // the estimate follows the usage this run has measured (the stub reports very little)
    assert.match(out.pages[2].notes ?? '', /^needs approval: Gemini, 3 pages, est\. \$0\.01; rerun with --confirm-cost$/);
    assert.equal(out.pages[2].confidence, 'low');
    assert.deepEqual(out.summary.needs_approval, [3, 4, 5]);
    assert.equal(exitCodeFor(out), 4);
    // --confirm-cost lifts the cap
    const again = stub();
    const all = await ocrDocument({ input: scans('cap', 5), language: 'en', runId: 'gate-cap-confirm', engine: 'gemini', confirmCost: true });
    assert.equal(again.calls, 5);
    assert.equal(exitCodeFor(all), 0);
  } finally { delete process.env.AW_OCR_GEMINI_CAP; }
});

test('ocr gate counts earlier calls in the same run', async () => {
  process.env.AW_OCR_GEMINI_CAP = '3';
  try {
    const dir = join(root, '.academic-helper', 'runs', 'gate-run'); mkdirSync(dir, { recursive: true });
    // two pages already reserved by an earlier aw ocr with this run id
    writeFileSync(join(dir, 'gemini-ocr-reserved.jsonl'), [1, 2].map((n) => JSON.stringify({ ts: 't', pid: 1, pages: 1, page_numbers: [n] })).join('\n') + '\n');
    const state = stub();
    const out = await ocrDocument({ input: scans('prior', 3), language: 'en', runId: 'gate-run', engine: 'gemini' });
    assert.equal(state.calls, 1);
    assert.deepEqual(out.summary.needs_approval, [2, 3]);
    assert.match(out.pages[1].notes ?? '', /needs approval: Gemini, 2 pages, est\. \$0\.01; rerun/);
  } finally { delete process.env.AW_OCR_GEMINI_CAP; }
});

test('ocr model override requires confirm-cost', async () => {
  const state = stub();
  const input = scans('override', 1);
  await assert.rejects(ocrDocument({ input, language: 'en', runId: 'ov', engine: 'gemini', geminiModel: 'gemini-3.1-pro-preview' }), /needs the author's approval.*--confirm-cost/);
  await assert.rejects(ocrDocument({ input, language: 'en', runId: 'ov', engine: 'claude', claudeModel: 'claude-opus-5-5' }), /--confirm-cost/);
  assert.equal(state.calls, 0);
  const seen: string[] = [];
  __setTransport(async (r) => { seen.push(r.model); return { text: JSON.stringify([{ page_number: 1, text: 't', is_born_digital: false }]), finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  await ocrDocument({ input, language: 'en', runId: 'ov2', engine: 'gemini', geminiModel: 'gemini-3.1-pro-preview', confirmCost: true });
  assert.deepEqual(seen, ['gemini-3.1-pro-preview']);
});

test('ocr gate env var cannot raise the cap', async () => {
  process.env.AW_OCR_GEMINI_CAP = '1000';
  try {
    const state = stub();
    const out = await ocrDocument({ input: scans('raise', 22), language: 'he', runId: 'gate-raise', engine: 'gemini' });
    assert.equal(state.calls, 20);
    assert.equal(out.summary.needs_approval.length, 2);
    assert.equal(exitCodeFor(out), 4);
  } finally { delete process.env.AW_OCR_GEMINI_CAP; }
});

test('ocr rejects a run id that is a path', async () => {
  stub();
  for (const runId of ['../escape', '/abs/run', 'a/b', 'a\\b']) {
    await assert.rejects(ocrDocument({ input: scans('path', 1), language: 'he', runId, engine: 'gemini' }), /invalid --run id/);
  }
});

test('ocr gate reserves a page before the Gemini request, so a failed or killed call still counts', async () => {
  __setTransport(async () => { throw new Error('connection reset mid-request'); });
  await assert.rejects(ocrDocument({ input: scans('killed', 1), language: 'he', runId: 'gate-killed', engine: 'gemini' }));
  assert.equal(countGeminiOcr('gate-killed'), 1);
});

test('ocr --pages on an image folder keeps each image\'s own page number', async () => {
  stub();
  const out = await ocrDocument({ input: scans('subset', 5), language: 'he', runId: 'gate-subset', engine: 'gemini', pages: '2,4-5' });
  assert.deepEqual(out.pages.map((p) => p.page_number), [2, 4, 5]);
  assert.deepEqual([...pageSet('1-3,7')], [1, 2, 3, 7]);
  assert.throws(() => pageSet('3-1'), /invalid --pages/);
});

test('ocr rejects a Gemini reply with missing or extra pages', async () => {
  __setTransport(async () => ({ text: JSON.stringify([]), finishReason: 'STOP', usage: { in: 1, out: 1 } }));
  await assert.rejects(ocrDocument({ input: scans('missing', 1), language: 'he', runId: 'gate-missing', engine: 'gemini' }), /missing, extra or duplicate pages/);
});

test('a cut last line in usage.jsonl does not stop the run', async () => {
  process.env.AW_OCR_GEMINI_CAP = '1';
  try {
    const dir = join(root, '.academic-helper', 'runs', 'gate-cut'); mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, 'usage.jsonl'), '{"run_id":"gate-cut","step":"ocr","prov');
    stub();
    const out = await ocrDocument({ input: scans('cut', 3), language: 'en', runId: 'gate-cut', engine: 'gemini' });
    assert.match(out.pages[1].notes ?? '', /^needs approval: Gemini, 2 pages, est\. \$0\.01; rerun/);
  } finally { delete process.env.AW_OCR_GEMINI_CAP; }
});

test('the dollar limit in the middle of a run keeps the pages paid for and does not count the refused page as sent', async () => {
  // the date is fixed: at this price each page reports usage worth about $0.99, so the fourth no longer fits under $3
  mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-12-22T00:00:00Z') });
  let calls = 0;
  __setTransport(async () => { calls += 1; return { text: JSON.stringify([{ page_number: 1, text: 'text', is_born_digital: false, confidence: 'high' }]), finishReason: 'STOP', usage: { in: 1_320_000, out: 1 } }; });
  const out = await ocrDocument({ input: scans('dollars', 6), language: 'en', runId: 'gate-dollars', engine: 'gemini' });
  assert.equal(calls, 3);
  assert.deepEqual(out.pages.map((p) => p.text), ['text', 'text', 'text', '', '', '']);
  assert.equal(countGeminiOcr('gate-dollars'), 3);
  assert.match(out.pages[3].notes ?? '', /^stopped at the dollar limit: .*AW_MAX_USD/);
  assert.doesNotMatch(out.pages[3].notes ?? '', /approval|confirm-cost/);
  assert.deepEqual(out.summary.limit_reached, [4, 5, 6]);
  assert.deepEqual(out.summary.needs_approval, []);
  assert.equal(exitCodeFor(out), 4);
  mock.timers.reset();
});

test('a request refused with 4xx gives its page back, so tries with a wrong key do not block the right one', async () => {
  process.env.AW_OCR_GEMINI_CAP = '1';
  try {
    __setTransport(async () => { throw Object.assign(new Error('API key not valid'), { status: 400 }); });
    for (let i = 0; i < 2; i += 1) await assert.rejects(ocrDocument({ input: scans('wrongkey', 1), language: 'he', runId: 'gate-wrongkey', engine: 'gemini' }), /API key not valid/);
    assert.equal(countGeminiOcr('gate-wrongkey'), 0);
    const state = stub();
    await ocrDocument({ input: scans('wrongkey', 1), language: 'he', runId: 'gate-wrongkey', engine: 'gemini' });
    assert.equal(state.calls, 1);
  } finally { delete process.env.AW_OCR_GEMINI_CAP; }
});

test('a paid page that goes over the token limit is kept', async () => {
  process.env.AW_MAX_USD = '1000';
  try {
    __setTransport(async () => ({ text: JSON.stringify([{ page_number: 1, text: 'text', is_born_digital: false, confidence: 'high' }]), finishReason: 'STOP', usage: { in: 1, out: 5_100_000 } }));
    const out = await ocrDocument({ input: scans('tokens', 1), language: 'en', runId: 'gate-tokens', engine: 'gemini' });
    assert.equal(out.pages[0]!.text, 'text');
    assert.deepEqual(out.summary.limit_reached, []);
  } finally { delete process.env.AW_MAX_USD; }
});
