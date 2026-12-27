import { test } from 'node:test';
import assert from 'node:assert/strict';
import { judge } from '../src/judge.js';
import { __setTransport } from '../src/gemini.js';
import { setPathArguments } from '../src/paths.js';
setPathArguments(['--data-dir', '/tmp/aw-t6-data', '--project-dir', '/tmp/aw-t6-project']);

test('the judge is Gemini, same_family when the finder is gemini', async () => {
  process.env.GOOGLE_API_KEY = 'test-key';
  __setTransport(async () => ({ text: '{"v":[]}', finishReason: 'STOP', usage: { in: 1, out: 1 } }));
  const r = await judge({ step: 'proofread.verify', prompt: 'p', schema: { type: 'object' }, runId: 't', finderProvider: 'gemini' });
  assert.equal(r.sameFamily, true);
});
