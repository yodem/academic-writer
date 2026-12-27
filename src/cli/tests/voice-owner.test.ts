// One saved writing style serves every project, but not a project whose article is by someone else.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setPathArguments } from '../src/paths.ts';
import { applyPlan, __setDataDir as setReviseData } from '../src/revise.ts';
import { voiceBundle, __setDataDir } from '../src/voice.ts';
import { foreignVoice, ownVoiceFile, setVoiceOwner } from '../src/voice-owner.ts';

function setup(author: string | undefined, owner: string | undefined): { project: string; data: string } {
  const root = mkdtempSync(join(tmpdir(), 'aw-owner-'));
  const project = join(root, 'proj'); const data = join(root, 'data');
  mkdirSync(join(project, '.academic-helper'), { recursive: true });
  mkdirSync(join(data, 'voice'), { recursive: true });
  writeFileSync(join(project, '.academic-helper', 'profile.md'), `# Profile\n${author ? `author_key: ${author}\n` : 'author_key:\nfieldOfStudy: x\n'}`);
  writeFileSync(join(data, 'voice', 'rules.md'), 'never write this\n');
  writeFileSync(join(data, 'voice', 'style-words.json'), '{"banned":[],"capped":[],"filler":[]}');
  writeFileSync(join(data, 'voice', 'profile.json'), '{}');
  if (owner) setVoiceOwner(data, owner);
  setPathArguments(['--data-dir', data, '--project-dir', project]);
  __setDataDir(data); setReviseData(data);
  return { project, data };
}

test('the store is left out only when both keys are known and differ', () => {
  for (const [author, owner, used] of [['dana', 'dana', true], ['dana', 'noa', false], [undefined, 'noa', true], ['dana', undefined, true]] as const) {
    const { project, data } = setup(author, owner);
    assert.equal(ownVoiceFile(project, data, 'rules.md') !== undefined, used, `${author} / ${owner}`);
    assert.equal(foreignVoice(project, data) === undefined, used);
  }
});

test('nothing is drafted in another author\'s style', async () => {
  setup('dana', 'noa');
  await assert.rejects(voiceBundle({ n: 1, pairs: 1, runId: 'r' }), /belongs to noa.*author is dana/u);
});

test('what an author says about their style is not saved into another author\'s store', async () => {
  const { project, data } = setup('dana', 'noa');
  const items = [
    { id: '1', category: 'voice_signal' as const, confirmed: true, proposal: { before: 'א', after: 'ב' } },
    { id: '2', category: 'voice_signal' as const, confirmed: true, proposal: { terms: { canon: [] } } },
  ];
  const result = await applyPlan({ runId: 'revise-owner', pluginVersion: '0', items });
  assert.deepEqual(result.applied, ['2']); // the terms belong to the project, so they are saved
  assert.match(result.notMade[0]!.reason, /belongs to noa/u);
  assert.ok(!existsSync(join(data, 'voice', 'pairs.jsonl')));
  assert.ok(existsSync(join(project, '.academic-helper', 'terms.json')));
  setVoiceOwner(data, 'dana');
  assert.deepEqual((await applyPlan({ runId: 'revise-owner-2', pluginVersion: '0', items: [items[0]!] })).applied, ['1']);
  assert.match(readFileSync(join(data, 'voice', 'pairs.jsonl'), 'utf8'), /"after":"ב"/u);
});
