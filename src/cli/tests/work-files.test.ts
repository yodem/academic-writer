// The one helper that writes and deletes in `.academic-helper`, and that the stores and the runs really go through it.
import { mock, test } from 'node:test';
import assert from 'node:assert/strict';
import fs, { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { appendEvent, emit, startRunOnce } from '../src/activity.ts';
import { addComments, loadState, markFile, openStore, textsOf, withStoreLock } from '../src/comments.ts';
import { appendLedger, appendLine } from '../src/ledger.ts';
import { isInside, setPathArguments } from '../src/paths.ts';
import { appendWork, inWork, removeWork, runFolderOf, writeWork } from '../src/work-files.ts';

const skip = process.platform === 'win32' && 'links need rights on Windows';
function project(): { root: string; helper: string; away: string } {
  const base = realpathSync(mkdtempSync(join(tmpdir(), 'aw-work-')));
  const root = join(base, 'proj'); const away = join(base, 'away'); const helper = join(root, '.academic-helper');
  for (const folder of [helper, away]) mkdirSync(folder, { recursive: true });
  setPathArguments(['--data-dir', join(base, 'data'), '--project-dir', root]);
  return { root, helper, away };
}

test('a link anywhere on the way out of the project stops a write and a delete', { skip }, () => {
  const { helper, away } = project();
  writeFileSync(join(away, 'x.json'), 'mine');
  symlinkSync(away, join(helper, 'runs'));
  mkdirSync(join(helper, 'reviews', 'a'), { recursive: true });
  symlinkSync(join(away, 'x.json'), join(helper, 'reviews', 'a', 'x.json'));
  symlinkSync(join(away, 'none.json'), join(helper, 'reviews', 'a', 'none.json')); // to a file that is not there yet
  symlinkSync(away, join(helper, 'reviews', 'a', 'round'));
  for (const path of [['runs', 'x.json'], ['reviews', 'a', 'x.json'], ['reviews', 'a', 'none.json'], ['reviews', 'a', 'round', 'x.json']].map((part) => join(helper, ...part))) {
    for (const work of [() => writeWork(path, 'new'), () => appendWork(path, 'new'), () => removeWork(path)]) assert.throws(work, /leads somewhere else/u, path);
  }
  assert.deepEqual(readdirSync(away), ['x.json']);
  assert.equal(readFileSync(join(away, 'x.json'), 'utf8'), 'mine');
  for (const path of [helper, join(helper, '..', 'x.json'), join(away, 'x.json')]) assert.throws(() => inWork(path), /not inside/u, path);
});

test('a project that is reached through a link works, and so does a work folder that lies elsewhere in the project', { skip }, () => {
  const { root, helper, away } = project();
  symlinkSync(root, join(away, 'same'));
  writeWork(join(away, 'same', '.academic-helper', 'runs', 'r1', 'a.json'), 'a');
  assert.equal(readFileSync(join(helper, 'runs', 'r1', 'a.json'), 'utf8'), 'a');
  mkdirSync(join(root, 'kept'));
  symlinkSync(join(root, 'kept'), join(helper, 'reviews'));
  writeWork(join(helper, 'reviews', 'x', 'b.json'), 'b');
  assert.equal(readFileSync(join(root, 'kept', 'x', 'b.json'), 'utf8'), 'b');
});

test('a review store with a linked events file, lock or folder is neither read nor written', { skip }, () => {
  const { root, helper, away } = project();
  const store = openStore(root, join(root, 'a.docx'));
  writeFileSync(join(root, 'a.docx'), 'x');
  markFile(store, join(root, 'a.docx'));
  const events = join(store.folder, 'events.jsonl'); const line = readFileSync(events, 'utf8');
  const target = join(away, 'events.jsonl'); writeFileSync(target, line);
  unlinkSync(events); symlinkSync(target, events);
  assert.throws(() => loadState(store), /leads somewhere else/u);
  assert.throws(() => addComments(store, [], textsOf([])), /leads somewhere else/u);
  assert.equal(readFileSync(target, 'utf8'), line);
  unlinkSync(events);
  mkdirSync(join(away, 'lock')); symlinkSync(join(away, 'lock'), join(store.folder, 'events.lock'));
  assert.throws(() => withStoreLock(store.folder, () => assert.fail('worked under a linked lock')), /leads somewhere else/u);
  assert.deepEqual(readdirSync(join(away, 'lock')), []);
  symlinkSync(join(away, 'lock'), join(helper, 'reviews', 'b-1'));
  assert.throws(() => withStoreLock(join(helper, 'reviews', 'b-1'), () => assert.fail('worked in a linked folder')), /leads somewhere else/u);
  assert.deepEqual(readdirSync(join(away, 'lock')), []);
});

test('the files of a run go through the helper, and a run needs a plain name', { skip }, () => {
  const { root, helper, away } = project();
  const target = join(away, 'x.jsonl'); writeFileSync(target, 'mine\n');
  mkdirSync(join(helper, 'runs', 'r1'), { recursive: true });
  for (const name of ['usage.jsonl', 'activity.jsonl', 'charges.jsonl']) symlinkSync(target, join(helper, 'runs', 'r1', name));
  const row = { run_id: 'r1', step: 's', provider: 'p', model: 'm', input_tokens: 0, output_tokens: 0, cost_usd: 0, latency_ms: 0, exit: 'OK' as const, same_family: false };
  assert.throws(() => appendLedger(row), /leads somewhere else/u);
  assert.throws(() => appendLine(join(helper, 'runs', 'r1', 'charges.jsonl'), {}), /leads somewhere else/u);
  appendEvent('r1', { v: 1, ts: '', run: 'r1', flow: 'write', kind: 'run_start' }, root); // it only warns
  assert.equal(readFileSync(target, 'utf8'), 'mine\n');
  for (const name of ['../r1', '..', '.', '', 'a/b', 'a\\b', '-r', 'r.', 'r 1', 'C:x', 'r\n']) {
    assert.throws(() => runFolderOf(root, name), /cannot be the name of a run/u, name);
    assert.throws(() => startRunOnce(name, 'write', root), /cannot be the name of a run/u, name);
    assert.throws(() => appendLedger({ ...row, run_id: name }), /cannot be the name of a run/u, name);
  }
  for (const name of ['r1', 'edit-x-20261015-1430', 'review-ch-1.2', 'ריצה_1']) assert.ok(runFolderOf(root, name).endsWith(name));
  emit('r2', 'write', 'run_start', {}, root);
  assert.ok(existsSync(join(helper, 'runs', 'r2', 'activity.jsonl')));
});

test('a name below a file is in no folder, and asking about it is no error', () => {
  const { root } = project();
  writeFileSync(join(root, 'a.txt'), 'x');
  assert.equal(isInside(root, join(root, 'a.txt', 'below')), false);
  assert.equal(isInside(root, join(root, 'new', 'below')), true);
});

/** Runs `work` while the first look at `path` finds nothing and `appear` puts something there right after it, as another command does. */
function appearing<T>(path: string, appear: () => void, work: () => T): T {
  const real = fs.realpathSync; let done = false;
  const look = mock.method(fs, 'realpathSync', ((at: string) => {
    try { return real(at); } catch (error) { if (at === path && !done) { done = true; appear(); } throw error; }
  }) as typeof fs.realpathSync);
  syncBuiltinESMExports();
  try { const result = work(); assert.ok(done, 'the path was looked at'); return result; } finally { look.mock.restore(); syncBuiltinESMExports(); }
}
test('a lock that another command makes during the check is not taken for a link, and a link made then is still refused', () => {
  const folder = join(fs.realpathSync(fs.mkdtempSync(join(tmpdir(), 'aw-appear-'))), '.academic-helper', 'reviews', 'a');
  fs.mkdirSync(folder, { recursive: true });
  const lock = join(folder, 'events.lock');
  assert.equal(appearing(lock, () => fs.mkdirSync(lock), () => inWork(lock)), lock);
  const link = join(folder, 'other.lock');
  assert.throws(() => appearing(link, () => fs.symlinkSync(join(folder, 'nowhere'), link, 'junction'), () => inWork(link)), /a link there leads somewhere else/);
});
