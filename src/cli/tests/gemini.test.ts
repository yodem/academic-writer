import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { callGemini, __setTransport } from '../src/gemini.ts';
import { setPathArguments } from '../src/paths.ts';

const cliTemp = mkdtempSync(join(tmpdir(), 'aw-cli-ledger-'));
setPathArguments(['--data-dir', cliTemp, '--project-dir', cliTemp]);

test('truncated reply is ERROR, never partial JSON', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  __setTransport(async () => ({ text: '{"a":', finishReason: 'MAX_TOKENS', usage: { in: 10, out: 5 } }));
  await assert.rejects(callGemini({ step: 'proofread.find', system: '', parts: ['x'], runId: 't' }),
    (e: unknown) => e instanceof Error && /ERROR.*proofread\.find.*MAX_TOKENS/.test(e.message));
});

test('schema-valid reply parses', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  __setTransport(async () => ({ text: '{"ok":true}', finishReason: 'STOP', usage: { in: 10, out: 5 } }));
  const r = await callGemini({ step: 'proofread.find', system: '', parts: ['x'], runId: 't', responseSchema: { type: 'object' } });
  assert.deepEqual(r.json, { ok: true });
});

test('schema parse failures have the specified error', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  __setTransport(async () => ({ text: '{bad', finishReason: 'STOP', usage: { in: 1, out: 1 } }));
  await assert.rejects(callGemini({ step: 'proofread.find', system: '', parts: [], runId: 'parse', responseSchema: {} }), /ERROR proofread.find: invalid JSON/);
});

test('plaintext secrets.json is not an API key source', async () => {
  const oldKey = process.env.GOOGLE_API_KEY;
  const oldProject = process.env.CLAUDE_PROJECT_DIR;
  const project = mkdtempSync(join(tmpdir(), 'aw-cli-test-'));
  delete process.env.GOOGLE_API_KEY;
  mkdirSync(join(project, '.academic-helper'), { recursive: true });
  writeFileSync(join(project, '.academic-helper', 'secrets.json'), JSON.stringify({ GOOGLE_API_KEY: 'planted-secret' }));
  setPathArguments(['--data-dir', project, '--project-dir', project]);
  try {
    await assert.rejects(callGemini({ step: 'proofread.find', system: '', parts: ['x'], runId: 't' }), /ERROR.*proofread\.find.*key/i);
  } finally {
    rmSync(project, { recursive: true, force: true });
    if (oldKey === undefined) delete process.env.GOOGLE_API_KEY;
    else process.env.GOOGLE_API_KEY = oldKey;
    if (oldProject === undefined) delete process.env.CLAUDE_PROJECT_DIR;
    else process.env.CLAUDE_PROJECT_DIR = oldProject;
  }
});

test('gemini sends the least thinking for the ocr route', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  const { thinkingConfigFor } = await import('../src/gemini.ts');
  let seen: { model: string; thinking_budget?: number } | undefined;
  __setTransport(async (r) => { seen = r; return { text: 'x', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  await callGemini({ step: 'ocr', system: '', parts: ['x'], runId: 'think-route' });
  assert.equal(seen?.model, 'gemini-3.8-flash');
  assert.equal(seen?.thinking_budget, 0);
  assert.deepEqual(thinkingConfigFor(seen!.model, seen!.thinking_budget), { thinkingConfig: { thinkingLevel: 'LOW' } });
  assert.deepEqual(thinkingConfigFor('gemini-2.5-flash', 0), { thinkingConfig: { thinkingBudget: 0 } });
});

test('a Pro override is sent the lowest thinking level of its family', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  const { thinkingConfigFor } = await import('../src/gemini.ts');
  let seen: { model: string; thinking_budget?: number } | undefined;
  __setTransport(async (r) => { seen = r; return { text: 'x', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  await callGemini({ step: 'ocr', system: '', parts: ['x'], runId: 'think-pro', model: 'gemini-3.1-pro-preview' });
  assert.equal(seen?.model, 'gemini-3.1-pro-preview');
  assert.deepEqual(thinkingConfigFor(seen!.model, seen!.thinking_budget), { thinkingConfig: { thinkingLevel: 'LOW' } });
  assert.deepEqual(thinkingConfigFor('gemini-2.5-pro', 0), {});
  assert.deepEqual(thinkingConfigFor('gemini-3.8-flash', undefined), {});
});

test('gemini omits thinkingConfig for a Pro override', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  const { thinkingConfigFor } = await import('../src/gemini.ts');
  assert.deepEqual(thinkingConfigFor('gemini-2.5-pro', 0), {});
  let seen: { model: string; thinking_budget?: number } | undefined;
  __setTransport(async (r) => { seen = r; return { text: 'x', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  // a route that sets no level; 2.5 Pro has no price, so the call takes the priced Pro model
  await callGemini({ step: 'revise.classify', system: '', parts: ['x'], runId: 'think-pro-no-level', model: 'gemini-3.1-pro-preview' });
  assert.equal(seen?.model, 'gemini-3.1-pro-preview');
  assert.deepEqual(thinkingConfigFor(seen!.model, seen!.thinking_budget), {});
});

test('a maxOutputTokens that is no positive number is refused before anything is priced or sent', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  let sent = 0;
  __setTransport(async () => { sent += 1; return { text: 'x', finishReason: 'STOP', usage: { in: 1, out: 1 } }; });
  for (const maxOutputTokens of [Number.NaN, 0, -5]) {
    await assert.rejects(callGemini({ step: 'proofread.find', system: '', parts: ['x'], runId: 'bad-max', maxOutputTokens }), /ERROR proofread.find: maxOutputTokens/);
  }
  assert.equal(sent, 0);
});
