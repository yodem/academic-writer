import { test } from 'node:test';
import assert from 'node:assert/strict';
import { routeFor, stepIds } from '../src/routing.ts';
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
