import { test } from 'node:test';
import assert from 'node:assert/strict';
import { runProofread, __stubs } from '../src/proofread.js';
import { __setTransport } from '../src/gemini.js';
import { setPathArguments } from '../src/paths.js';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

function paths(): string { const base = mkdtempSync(join(tmpdir(), 'aw-proofread-')); setPathArguments(['--data-dir', base, '--project-dir', base]); return base; }

test('one find + one verify call per chunk; refute downgrades, never drops; must-catch never sent to verify', async () => {
  const calls: string[] = [];
  __stubs({
    find: async (chunk) => { calls.push('find'); return [{ id: `f${chunk.index}`, line: chunk.startLine, before: 'x', after: 'y', class: 'typo', meaningRisk: 'low' }]; },
    verify: async (changes) => { calls.push('verify'); assert.ok(changes.every((change) => !change.mustCatch)); return changes.map((change) => ({ id: change.id, verdict: change.id === 'f1' ? 'refute' : 'uphold' })); },
    mustCatch: async () => [{ id: 'm1', mustCatch: true, class: 'names_terms', before: 'a', after: 'b', line: 1, meaningRisk: 'low' }],
    memo: async () => 'Memo',
  });
  const chunks = Array.from({ length: 3 }, (_, index) => ({ id: `c${index}`, index, startLine: index + 1, endLine: index + 1, text: 'x' }));
  const result = await runProofread({ chunks, runId: 't', out: paths() });
  assert.equal(calls.filter((call) => call === 'find').length, 3);
  assert.equal(calls.filter((call) => call === 'verify').length, 3);
  assert.equal(result.changes.find((change) => change.id === 'f1')?.status, 'refuted');
  assert.ok(result.changes.find((change) => change.id === 'm1'));
});

test('hspell null-after candidate merges with finder correction as must-catch', async () => {
  const verified: string[] = [];
  __stubs({
    find: async (chunk) => [{ id: 'finder', line: chunk.startLine, before: 'ההיתיחסות', after: 'ההתייחסות', class: 'typo', meaningRisk: 'low' }],
    mustCatch: async () => [{ id: 'spell', line: 1, before: 'ההיתיחסות', after: null, class: 'typo', meaningRisk: 'low', mustCatch: true }],
    verify: async (changes) => { verified.push(...changes.map((change) => change.id)); return changes.map((change) => ({ id: change.id, verdict: 'uphold' })); },
    memo: async () => '',
  });
  const result = await runProofread({ chunks: [{ id: 'c', index: 0, startLine: 1, endLine: 1, text: 'ההיתיחסות' }], runId: 't-hspell', out: paths() });
  assert.deepEqual(verified, []);
  assert.equal(result.changes.find((change) => change.id === 'spell')?.after, 'ההתייחסות');
  assert.equal(result.changes.find((change) => change.id === 'spell')?.status, 'must-catch+finder');
});

test('overlapping must-catch correction supersedes finder candidate', async () => {
  let verifyCalls = 0;
  __stubs({
    find: async (chunk) => [{ id: 'finder-name', line: chunk.startLine, before: 'רש\'', after: 'רש\u05F4י', class: 'wrong_word', meaningRisk: 'low' }],
    mustCatch: async () => [{ id: 'term-name', line: 1, before: 'רש\'', after: 'רש\u05F4י', class: 'names_terms', meaningRisk: 'low', mustCatch: true }],
    verify: async (changes) => { verifyCalls += 1; return changes.map((change) => ({ id: change.id, verdict: 'uphold' })); },
    memo: async () => '',
  });
  const result = await runProofread({ chunks: [{ id: 'c', index: 0, startLine: 1, endLine: 1, text: 'רש\'' }], runId: 't-overlap', out: paths() });
  assert.equal(verifyCalls, 0);
  assert.equal(result.changes.find((change) => change.id === 'term-name')?.status, 'must-catch');
  assert.equal(result.changes.find((change) => change.id === 'finder-name')?.skipReason, 'superseded-by-must-catch');
});

test('find candidates retain the wrong_word class for contextual real-word errors', async () => {
  let verifyClass = '';
  __stubs({
    find: async (chunk) => [{ id: 'wrong', line: chunk.startLine, before: 'להתפשר אם', after: 'להתפשר עם', class: 'wrong_word', meaningRisk: 'medium' }],
    mustCatch: async () => [],
    verify: async (changes) => { verifyClass = changes[0]?.class ?? ''; return changes.map((change) => ({ id: change.id, verdict: 'uphold' })); },
    memo: async () => '',
  });
  await runProofread({ chunks: [{ id: 'c', index: 0, startLine: 1, endLine: 1, text: 'להתפשר אם' }], runId: 't-wrong-word', out: paths() });
  assert.equal(verifyClass, 'wrong_word');
});

test('a must-catch occurrence index survives contractChange into changes.json', async () => {
  const outDir = paths();
  __stubs({
    find: async () => [],
    mustCatch: async () => [{ id: 'cap1', line: 1, before: 'כמו כן', after: 'נוסף על כך', class: 'style_words', meaningRisk: 'low', mustCatch: true, occurrence: 2 }],
    verify: async () => [],
    memo: async () => '',
  });
  await runProofread({ chunks: [{ id: 'c', index: 0, startLine: 1, endLine: 1, text: 'כמו כן x כמו כן' }], runId: 't-occurrence', out: outDir });
  const written = JSON.parse(readFileSync(join(outDir, 'changes.json'), 'utf8')) as { changes: Array<{ before: string; occurrence?: number }> };
  const capped = written.changes.find((change) => change.before === 'כמו כן');
  assert.equal(capped?.occurrence, 2);
});

test('--only mechanical skips the editorial memo call', async () => {
  let memoCalls = 0;
  __stubs({ find: async () => [], verify: async () => [], mustCatch: async () => [], memo: async () => { memoCalls++; return 'memo'; } });
  const r = await runProofread({ chunks: 1, runId: 'onlymech', only: 'mechanical' });
  assert.equal(memoCalls, 0); assert.equal(r.memo, '');
});

test('a must-catch match that relies on a Hebrew prefix is reported for the author, never applied', async () => {
  __stubs({
    find: async (chunk) => [{ id: 'f1', line: chunk.startLine, before: 'מממש', after: 'מממש', class: 'typo', meaningRisk: 'low' }],
    mustCatch: async () => [{ id: 'mc-0001', line: 1, before: 'ממש', after: '', class: 'style_words', meaningRisk: 'medium', mustCatch: false, prefixed: true, finder: 'must-catch' }],
    verify: async (changes) => changes.map((change) => ({ id: change.id, verdict: 'uphold' })),
    memo: async () => '',
  });
  const result = await runProofread({ chunks: [{ id: 'c', index: 0, startLine: 1, endLine: 1, text: 'הוא מממש את הרעיון.' }], runId: 't-prefixed', out: paths() });
  const change = result.changes.find((item) => item.id === 'mc-0001');
  assert.equal(change?.status, 'suggestion');
  assert.notEqual(change?.applied, true);
  assert.notEqual(result.changes.find((item) => item.id === 'f1')?.status, 'superseded-by-must-catch');
});

test('a prefixed must-catch flag with no correction is not promoted by a finder correction', async () => {
  __stubs({
    find: async (chunk) => [{ id: 'f2', line: chunk.startLine, before: 'ממש', after: 'בדיוק', class: 'register', meaningRisk: 'low' }],
    mustCatch: async () => [{ id: 'mc-0002', line: 1, before: 'ממש', after: null, class: 'style_words', meaningRisk: 'medium', mustCatch: false, prefixed: true, finder: 'must-catch' }],
    verify: async (changes) => changes.map((change) => ({ id: change.id, verdict: 'refute' })),
    memo: async () => '',
  });
  const result = await runProofread({ chunks: [{ id: 'c', index: 0, startLine: 1, endLine: 1, text: 'הוא מממש רעיון.' }], runId: 't-prefixed-flag', out: paths() });
  const change = result.changes.find((item) => item.id === 'mc-0002');
  assert.notEqual(change?.mustCatch, true);
  assert.notEqual(change?.applied, true);
});

test('a convention suggestion is never applied, even when its risk comes back low', async () => {
  let verified = 0;
  __stubs({
    find: async (chunk) => [{ id: 'conv', line: chunk.startLine, before: 'אחר כך', after: 'לאחר מכן', class: 'register', meaningRisk: 'low', suggestion: true }],
    mustCatch: async () => [],
    verify: async (changes) => { verified += changes.length; return changes.map((change) => ({ id: change.id, verdict: 'uphold' })); },
    memo: async () => '',
  });
  const result = await runProofread({ chunks: [{ id: 'c', index: 0, startLine: 1, endLine: 1, text: 'אחר כך' }], runId: 't-suggestion', out: paths() });
  const change = result.changes.find((item) => item.id === 'conv');
  assert.equal(change?.meaningRisk, 'medium');
  assert.notEqual(change?.applied, true);
  assert.equal(verified, 0);
});

test('a memo refused at the dollar limit still writes the paid results, with a note', async () => {
  const oldKey = process.env.GOOGLE_API_KEY;
  process.env.GOOGLE_API_KEY = 'test-key';
  process.env.AW_MAX_USD = '0';
  let sent = 0;
  __setTransport(async () => { sent += 1; return { text: 'memo', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  __stubs({
    find: async (chunk) => [{ id: 'f', line: chunk.startLine, before: 'x', after: 'y', class: 'typo', meaningRisk: 'low' }],
    verify: async (changes) => changes.map((change) => ({ id: change.id, verdict: 'uphold' })),
    mustCatch: async () => [],
  });
  const out = paths();
  try {
    const result = await runProofread({ chunks: [{ id: 'c0', index: 0, startLine: 1, endLine: 1, text: 'x' }], runId: 'memo-cap', out });
    assert.equal(sent, 0);
    assert.equal(result.changes[0]?.status, 'verified');
    assert.match(readFileSync(join(out, 'changes.json'), 'utf8'), /"changes"/);
    for (const file of ['memo.md', 'report.md']) assert.match(readFileSync(join(out, file), 'utf8'), /memo was not written.*dollar limit.*AW_MAX_USD/i, file);
  } finally {
    delete process.env.AW_MAX_USD;
    if (oldKey === undefined) delete process.env.GOOGLE_API_KEY; else process.env.GOOGLE_API_KEY = oldKey;
  }
});

test('a find or verify refused at the dollar limit keeps the paid results, names what is missing, and a rerun pays only for the rest', async () => {
  const out = paths();
  const oldKey = process.env.GOOGLE_API_KEY;
  process.env.GOOGLE_API_KEY = 'test-key';
  __stubs({ mustCatch: async () => [], memo: async () => 'Memo' });
  let sent: string[] = [];
  __setTransport(async (r) => {
    sent.push(r.step);
    const line = Number(/absolute lines (\d+)/.exec(String(r.parts[0]))?.[1] ?? 0);
    const reply = r.step === 'proofread.find' ? { changes: [{ id: `f${line}`, line, before: 'x', after: 'y', class: 'typo', meaningRisk: 'low' }] }
      : { verdicts: [...String(r.parts[0]).matchAll(/"id":"(f\d+)"/g)].map((m) => ({ id: m[1], verdict: 'uphold' })) };
    return { text: JSON.stringify(reply), finishReason: 'STOP', usage: { in: 1, out: 30_000 } };
  });
  const chunks = Array.from({ length: 9 }, (_, index) => ({ id: `c${index}`, index, startLine: index + 1, endLine: index + 1, text: 'x' }));
  try {
    process.env.AW_MAX_USD = '0.5';
    const first = await runProofread({ chunks, runId: 'find-cap', out });
    const paid = sent.length;
    const found = sent.filter((step) => step === 'proofread.find').length;
    assert.ok(found > 0 && found < 9, String(found));
    assert.equal(first.changes.length, found);
    assert.match(first.incomplete ?? '', /CAP_REACHED.*not proofread: lines/s);
    assert.match(readFileSync(join(out, 'report.md'), 'utf8'), /not proofread.*lines/s);
    sent = [];
    process.env.AW_MAX_USD = '20';
    const second = await runProofread({ chunks, runId: 'find-cap', out });
    assert.equal(paid + sent.length, 18);
    assert.equal(second.changes.filter((change) => change.status === 'verified').length, 9);
    assert.equal(second.incomplete, undefined);
  } finally {
    delete process.env.AW_MAX_USD;
    if (oldKey === undefined) delete process.env.GOOGLE_API_KEY; else process.env.GOOGLE_API_KEY = oldKey;
  }
});

/** One run with a key and a stubbed network, for the tests below. */
async function withKey(work: () => Promise<void>, maxUsd?: string): Promise<void> {
  const oldKey = process.env.GOOGLE_API_KEY;
  process.env.GOOGLE_API_KEY = 'test-key';
  if (maxUsd) process.env.AW_MAX_USD = maxUsd;
  try { await work(); } finally {
    delete process.env.AW_MAX_USD;
    if (oldKey === undefined) delete process.env.GOOGLE_API_KEY; else process.env.GOOGLE_API_KEY = oldKey;
  }
}
const oneChunk = [{ id: 'c0', index: 0, startLine: 1, endLine: 1, text: 'x' }];
const found = JSON.stringify({ changes: [{ id: 'f1', line: 1, before: 'x', after: 'y', class: 'typo', meaningRisk: 'low' }] });

test('a paid answer that goes over the token limit is kept and used; only unsent requests are missing', async () => {
  const out = paths();
  __stubs({ mustCatch: async () => [], memo: async () => 'Memo' });
  const sent: string[] = [];
  __setTransport(async (r) => {
    sent.push(r.step);
    return r.step === 'proofread.find' ? { text: found, finishReason: 'STOP', usage: { in: 1, out: 1_100_000 } }
      : { text: JSON.stringify({ verdicts: [{ id: 'f1', verdict: 'uphold' }] }), finishReason: 'STOP', usage: { in: 1, out: 1 } };
  });
  await withKey(async () => {
    const first = await runProofread({ chunks: oneChunk, runId: 'token-over', out });
    assert.equal(first.changes.length, 1);
    assert.match(first.incomplete ?? '', /token limit.*unverified/s);
    assert.doesNotMatch(first.incomplete ?? '', /not proofread/);
    assert.deepEqual(sent, ['proofread.find']);
    const second = await runProofread({ chunks: oneChunk, runId: 'token-over', out });
    assert.deepEqual(sent, ['proofread.find', 'proofread.verify']);
    assert.equal(second.changes[0]?.status, 'verified');
  }, '100');
});

test('a paid reply that is not valid is not saved, so a rerun asks again', async () => {
  const out = paths();
  __stubs({ mustCatch: async () => [], verify: async (changes) => changes.map((change) => ({ id: change.id, verdict: 'uphold' })), memo: async () => 'Memo' });
  for (const bad of ['{}', '{"changes":[{"id":"f1"}]}']) {
    __setTransport(async () => ({ text: bad, finishReason: 'STOP', usage: { in: 1, out: 1 } }));
    await withKey(async () => { await assert.rejects(runProofread({ chunks: oneChunk, runId: 'bad-reply', out }), /ERROR proofread\.find: invalid reply/); });
  }
  __setTransport(async () => ({ text: found, finishReason: 'STOP', usage: { in: 1, out: 1 } }));
  await withKey(async () => {
    const result = await runProofread({ chunks: oneChunk, runId: 'bad-reply', out });
    assert.equal(result.changes[0]?.status, 'verified');
  });
});

test('a saved row that is no record with a text key is skipped with a warning, not fatal', async () => {
  const out = paths();
  writeFileSync(join(out, '.proofread-paid.jsonl'), 'null\n7\n"text"\n[]\n{"value":1}\n{"key":3,"value":1}\n');
  __stubs({ mustCatch: async () => [], verify: async (changes) => changes.map((change) => ({ id: change.id, verdict: 'uphold' })), memo: async () => 'Memo' });
  __setTransport(async () => ({ text: found, finishReason: 'STOP', usage: { in: 1, out: 1 } }));
  const warnings: string[] = [];
  const write = process.stderr.write;
  process.stderr.write = ((text: string) => { warnings.push(String(text)); return true; }) as typeof process.stderr.write;
  try {
    await withKey(async () => {
      const result = await runProofread({ chunks: oneChunk, runId: 'bad-rows', out });
      assert.equal(result.changes[0]?.status, 'verified');
    });
  } finally { process.stderr.write = write; }
  assert.match(warnings.join(''), /\.proofread-paid\.jsonl has 6 row\(s\)/);
});

test('each request reserves and asks for what it can need, not always the step ceiling; a cut reply is asked again at the ceiling', async () => {
  const out = paths();
  __stubs({ mustCatch: async () => [], memo: async () => 'Memo' });
  const asked: Array<[string, number]> = [];
  let cut = true;
  __setTransport(async (r) => {
    asked.push([r.step, r.maxOutputTokens]);
    if (r.step === 'proofread.find' && cut) { cut = false; return { text: '', finishReason: 'MAX_TOKENS', usage: { in: 1, out: 1 } }; }
    return r.step === 'proofread.find' ? { text: found, finishReason: 'STOP', usage: { in: 1, out: 1 } }
      : { text: JSON.stringify({ verdicts: [{ id: 'f1', verdict: 'uphold' }] }), finishReason: 'STOP', usage: { in: 1, out: 1 } };
  });
  await withKey(async () => {
    const result = await runProofread({ chunks: oneChunk, runId: 'sized', out });
    assert.equal(result.changes[0]?.status, 'verified');
  });
  assert.deepEqual(asked.map(([step]) => step), ['proofread.find', 'proofread.find', 'proofread.verify']);
  assert.ok(asked[0]![1] < 32768 && asked[2]![1] < 32768, JSON.stringify(asked));
  assert.equal(asked[1]![1], 32768);
});

test('a cut reply that was already asked at the step ceiling is not paid for a second time', async () => {
  const out = paths();
  __stubs({ mustCatch: async () => [], memo: async () => 'Memo' });
  const asked: number[] = [];
  __setTransport(async (r) => { asked.push(r.maxOutputTokens); return { text: '', finishReason: 'MAX_TOKENS', usage: { in: 1, out: 1 } }; });
  await withKey(async () => {
    await assert.rejects(runProofread({ chunks: [{ id: 'c0', index: 0, startLine: 1, endLine: 1, text: 'x'.repeat(40_000) }], runId: 'cut-at-ceiling', out }), /MAX_TOKENS/);
  });
  assert.deepEqual(asked, [32768]);
});
