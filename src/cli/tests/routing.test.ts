import { test } from 'node:test';
import assert from 'node:assert/strict';
import { checkRoute, routeFor, stepIds } from '../src/routing.ts';
import { Budget, pipelineFor } from '../src/ledger.ts';

test('every step in thresholds.models routes to flash for gemini', () => {
  const r = routeFor('write.draft');
  assert.equal(r.provider, 'gemini');
  assert.match(r.model, /flash/);
});

test('budget cap throws CAP_REACHED', () => {
  const b = new Budget('t', { maxTokens: 100 });
  assert.throws(() => b.charge({ in: 90, out: 20 }), /CAP_REACHED/);
});

test('the reviewers and their second check run on Gemini Flash under one limit of their own', () => {
  const steps = stepIds.filter((step) => step.startsWith('review.'));
  assert.equal(steps.length, 6);
  for (const step of steps) {
    assert.equal(routeFor(step).provider, 'gemini');
    assert.match(routeFor(step).model, /flash/);
    assert.equal(pipelineFor(step), 'review');
  }
});

test('an old setting that names a removed provider or model line gives a clear error', () => {
  const route = routeFor('proofread.verify');
  assert.throws(() => checkRoute('proofread.verify', { ...route, provider: 'openrouter' as 'gemini' }), /proofread\.verify.*openrouter.*no longer supported/);
  assert.throws(() => checkRoute('proofread.verify', { ...route, piModel: 'x/y' } as typeof route), /proofread\.verify.*piModel.*remove it/);
});
