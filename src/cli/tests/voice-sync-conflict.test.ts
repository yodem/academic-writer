import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { join } from 'node:path';
import { setPathArguments } from '../src/paths.ts';
import { voiceSync, pageStore, unpageStore, __setDataDir } from '../src/voice.ts';

type Remote = { exists: boolean; version: number; body: string; puts: number; noVersion?: boolean; failPut?: boolean; lost?: boolean; moveAfterGet?: boolean };
// A fake Trove CLI that keeps one book, with the version check of `items put --expect-version`.
const FAKE = `#!/usr/bin/env node
const fs = require('fs'); const file = process.env.FAKE_TROVE; const r = JSON.parse(fs.readFileSync(file, 'utf8'));
const a = process.argv.slice(2); const cmd = a[1]; const save = () => fs.writeFileSync(file, JSON.stringify(r));
const flag = name => a[a.indexOf(name) + 1];
if (cmd === 'list') console.log(JSON.stringify({ items: r.exists ? [{ id: 'abc', title: 'Voice Store — tester' }] : [] }));
else if (cmd === 'history') console.log(JSON.stringify(r.noVersion ? {} : { currentVersion: r.version }));
else if (cmd === 'read') { console.log(JSON.stringify({ items: [{ pageCount: 1, pages: [{ pageNum: 1, content: r.body }], next: null }] })); if (r.moveAfterGet) { r.version++; r.moveAfterGet = false; save(); } }
else if (cmd === 'import') { r.exists = true; r.version = 1; r.puts++; r.body = fs.readFileSync(a[2], 'utf8'); save(); }
else if (cmd === 'put') {
  if (r.failPut) process.exit(1);
  if (Number(flag('--expect-version')) !== r.version) { console.error('VERSION_CONFLICT'); process.exit(1); }
  r.puts++; if (!r.lost) { r.version++; r.body = fs.readFileSync(flag('-f'), 'utf8'); } save();
}
`;

function files(rules: string, extra: Record<string, string> = {}): Record<string, string> {
  return { 'profile.json': '{"schemaVersion":1,"voiceVersion":"zzz"}', 'exemplars.jsonl': '{"id":"e1"}\n', 'pairs.jsonl': '', 'style-words.json': '{"banned":[],"capped":[],"filler":[]}', 'rules.md': rules, 'CHANGELOG.jsonl': '', ...extra };
}
function setup(t: { after: (fn: () => void) => void }, remote?: Record<string, string>) {
  const root = mkdtempSync(join(tmpdir(), 'aw-sync-'));
  mkdirSync(join(root, 'bin')); writeFileSync(join(root, 'bin/trove'), ''); chmodSync(join(root, 'bin/trove'), 0o755);
  const state = join(root, 'remote.json');
  writeFileSync(state, JSON.stringify({ exists: remote !== undefined, version: remote ? 1 : 0, body: remote ? JSON.stringify(remote) : '', puts: 0 }));
  mkdirSync(join(root, 'proj/.academic-helper'), { recursive: true });
  writeFileSync(join(root, 'proj/.academic-helper/profile.md'), 'author_key: tester\n');
  const savedPath = process.env.PATH;
  process.env.PATH = `${join(root, 'bin')}:${savedPath ?? ''}`;
  // The sync starts trove with an allow-listed environment, so the path of the book is written into the fake.
  writeFileSync(join(root, 'bin/trove'), FAKE.replace('process.env.FAKE_TROVE', JSON.stringify(state)));
  t.after(() => { process.env.PATH = savedPath; });
  const machine = (name: string) => {
    const data = join(root, name); const dir = join(data, 'voice');
    mkdirSync(dir, { recursive: true });
    return {
      dir,
      use(): void { __setDataDir(data); setPathArguments(['--data-dir', data, '--project-dir', join(root, 'proj')]); },
      write(values: Record<string, string>): void { for (const [file, text] of Object.entries(values)) writeFileSync(join(dir, file), text); },
      read: (file: string): string => readFileSync(join(dir, file), 'utf8'),
    };
  };
  const read = (): Remote => JSON.parse(readFileSync(state, 'utf8')) as Remote;
  return {
    machine, read,
    rules: (): string => (JSON.parse(unpageStore(read().body)) as Record<string, string>)['rules.md'],
    set(patch: Partial<Remote>): void { writeFileSync(state, JSON.stringify({ ...read(), ...patch })); },
    // Another writer: new content and a new version.
    edit(values: Record<string, string>): void { this.set({ version: read().version + 1, body: JSON.stringify(values) }); },
  };
}

test('first use: a push with no Trove store creates it and records the version', t => {
  const world = setup(t); const m = world.machine('a'); m.use(); m.write(files('one\n'));
  assert.match(voiceSync('push'), /synchronized .* \(version 1\)/);
  assert.equal(world.rules(), 'one\n');
  assert.equal((JSON.parse(m.read('.sync.json')) as { version: number }).version, 1);
});

test('first use: a store that was never synchronized and differs from Trove is neither pushed nor replaced', t => {
  const world = setup(t, files('theirs\n')); const m = world.machine('a'); m.use(); m.write(files('mine\n'));
  assert.throws(() => voiceSync('push'), /never synchronized/);
  assert.throws(() => voiceSync('pull'), /both the local and the Trove store changed/);
  assert.equal(m.read('rules.md'), 'mine\n');
  assert.equal(world.read().puts, 0);
});

test('one side changed: pull takes the Trove side, or keeps the local side, whatever the hashes compare as', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  world.edit(files('two\n', { 'profile.json': '{"schemaVersion":1,"voiceVersion":"000"}' }));
  voiceSync('pull');
  assert.equal(m.read('rules.md'), 'two\n');
  m.write({ 'rules.md': 'local\n' });
  assert.match(voiceSync('pull'), /only the local store changed/);
  assert.equal(m.read('rules.md'), 'local\n');
  assert.match(voiceSync('push'), /synchronized/);
  assert.equal(world.rules(), 'local\n');
});

test('concurrent edits: nothing changes, both are preserved, the report names the files, and one is chosen', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  m.write({ 'rules.md': 'mine\n' });
  world.edit(files('theirs\n'));
  assert.throws(() => voiceSync('push'), /version 2, not version 1/);
  assert.throws(() => voiceSync('pull'), /nothing was changed — see .*report\.md/);
  assert.equal(m.read('rules.md'), 'mine\n');
  assert.equal(world.rules(), 'theirs\n');
  const [conflict] = readdirSync(join(m.dir, 'conflicts'));
  assert.equal(m.read(`conflicts/${conflict}/local/rules.md`), 'mine\n');
  assert.equal(m.read(`conflicts/${conflict}/trove/rules.md`), 'theirs\n');
  const report = m.read(`conflicts/${conflict}/report.md`);
  assert.match(report, /- rules\.md/);
  assert.doesNotMatch(report, /- exemplars\.jsonl/);
  voiceSync('push', { overVersion: 2 });
  assert.equal(world.rules(), 'mine\n');
  assert.equal(m.read('backups/trove-v2/rules.md'), 'theirs\n');
});

test('concurrent edits: --take-trove replaces the local store and keeps an export of it', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  m.write({ 'rules.md': 'mine\n' });
  world.edit(files('theirs\n'));
  voiceSync('pull', { takeTrove: true });
  assert.equal(m.read('rules.md'), 'theirs\n');
  const kept = readdirSync(join(m.dir, 'backups')).map(name => m.read(`backups/${name}/rules.md`));
  assert.ok(kept.includes('mine\n'));
});

test('stale version: a write that lands between the check and the put is refused by Trove', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  m.write({ 'rules.md': 'mine\n' });
  world.set({ moveAfterGet: true });
  assert.throws(() => voiceSync('push'), /VERSION_CONFLICT|Command failed/);
  assert.equal(world.rules(), 'one\n');
});

test('no version from Trove: nothing is pushed', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  m.write({ 'rules.md': 'mine\n' });
  world.set({ noVersion: true });
  assert.throws(() => voiceSync('push'), /no version number/);
  assert.equal(world.read().puts, 0);
});

test('deletion: a push that would empty a file with content in Trove needs --allow-empty', t => {
  const words = '{"banned":["x"],"capped":[],"filler":[]}';
  const world = setup(t, files('one\n', { 'style-words.json': words })); const m = world.machine('a'); m.use();
  voiceSync('pull');
  m.write({ 'style-words.json': '{"banned":[],"capped":[],"filler":[]}' });
  rmSync(join(m.dir, 'rules.md'));
  assert.throws(() => voiceSync('push'), /would empty style-words\.json, rules\.md/);
  assert.equal(world.read().puts, 0);
  voiceSync('push', { allowEmpty: true });
  assert.equal(world.rules(), '');
});

test('deletion: a Trove store that disappeared is not created again by a plain push', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  world.set({ exists: false });
  assert.throws(() => voiceSync('push'), /no longer in Trove/);
  assert.equal(world.read().puts, 0);
  assert.throws(() => voiceSync('pull'), /no Trove voice store found/);
});

test('empty remote: pull keeps the local store', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  world.set({ version: 2, body: '' });
  assert.throws(() => voiceSync('pull'), /is empty; the local store was kept/);
  assert.equal(m.read('rules.md'), 'one\n');
});

test('interrupted push: a failed or lost write records nothing, and the retry succeeds', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  const before = m.read('.sync.json');
  m.write({ 'rules.md': 'mine\n' });
  world.set({ failPut: true });
  assert.throws(() => voiceSync('push'));
  world.set({ failPut: false, lost: true });
  assert.throws(() => voiceSync('push'), /does not hold what was pushed/);
  assert.equal(m.read('.sync.json'), before);
  world.set({ lost: false });
  assert.match(voiceSync('push'), /synchronized/);
  assert.equal(world.rules(), 'mine\n');
  // A write that landed without being recorded is recognised on retry.
  writeFileSync(join(m.dir, '.sync.json'), before);
  assert.match(voiceSync('push'), /already up to date \(version 2\)/);
});

test('interrupted pull: a failure while staging leaves the local store, and the retry succeeds', t => {
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  world.edit(files('two\n'));
  mkdirSync(join(m.dir, '.rules.md.pull'));
  assert.throws(() => voiceSync('pull'));
  assert.equal(m.read('rules.md'), 'one\n');
  rmSync(join(m.dir, '.rules.md.pull'), { recursive: true });
  voiceSync('pull');
  assert.equal(m.read('rules.md'), 'two\n');
});

test('interrupted pull: a half-replaced store is finished by the next pull and is not pushed', t => {
  const next = files('two\n', { 'exemplars.jsonl': '{"id":"e2"}\n' });
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  world.edit(next);
  const hash = (text: string): string => createHash('sha256').update(text).digest('hex');
  const state = JSON.parse(m.read('.sync.json')) as { hashes: Record<string, string> };
  m.write({ '.sync.json': JSON.stringify({ ...state, pending: { ...state.hashes, 'rules.md': hash('two\n'), 'exemplars.jsonl': hash(next['exemplars.jsonl']) } }), 'exemplars.jsonl': next['exemplars.jsonl'] });
  assert.throws(() => voiceSync('push'), /last pull was interrupted/);
  voiceSync('pull');
  assert.equal(m.read('rules.md'), 'two\n');
  assert.ok(!existsSync(join(m.dir, 'conflicts')));
});

/** src/cli/src/main.ts built as an `aw` on PATH, so that a written command runs as a user would run it. */
function awOnPath(t: { after: (fn: () => void) => void }): (command: string) => { status: number | null; stdout: string; stderr: string } {
  const bin = mkdtempSync(join(tmpdir(), 'aw-bin-'));
  t.after(() => rmSync(bin, { recursive: true, force: true }));
  const built = spawnSync(join(process.cwd(), 'node_modules', '.bin', 'esbuild'), [join(process.cwd(), 'src', 'main.ts'), '--bundle', '--platform=node', '--format=esm', '--target=node20', '--loader:.md=text', `--outfile=${join(bin, 'aw.mjs')}`, "--banner:js=import { createRequire as __r } from 'node:module'; const require = __r(import.meta.url);"], { encoding: 'utf8' });
  assert.equal(built.status, 0, built.stderr);
  writeFileSync(join(bin, 'aw'), `#!/bin/sh\nexec "${process.execPath}" "${join(bin, 'aw.mjs')}" "$@"\n`);
  chmodSync(join(bin, 'aw'), 0o755);
  return command => spawnSync('sh', ['-c', command], { cwd: bin, encoding: 'utf8', env: { ...process.env, PATH: `${bin}:${process.env.PATH ?? ''}` } });
}

test('interrupted pull, then a conflict: both commands in the report run as written', t => {
  const run = awOnPath(t);
  for (const keep of ['local', 'Trove']) {
    const world = setup(t, files('one\n')); const m = world.machine("a b's"); m.use();
    voiceSync('pull');
    world.edit(files('theirs\n'));
    const state = JSON.parse(m.read('.sync.json')) as { hashes: Record<string, string> };
    m.write({ '.sync.json': JSON.stringify({ ...state, pending: state.hashes }), 'rules.md': 'mine\n' });
    assert.throws(() => voiceSync('pull'), /nothing was changed/);
    const [conflict] = readdirSync(join(m.dir, 'conflicts'));
    const command = new RegExp(`^- Keep the ${keep} copy: (.+)$`, 'm').exec(m.read(`conflicts/${conflict}/report.md`))?.[1] ?? '';
    const result = run(command);
    assert.equal(result.status, 0, `${command}\n${result.stderr}`);
    assert.equal(m.read('rules.md'), keep === 'local' ? 'mine\n' : 'theirs\n');
    assert.equal(world.rules(), keep === 'local' ? 'mine\n' : 'theirs\n');
  }
});

test('interrupted pull, then an empty Trove store: the push command in the message runs as written', t => {
  const run = awOnPath(t);
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use();
  voiceSync('pull');
  const state = JSON.parse(m.read('.sync.json')) as { hashes: Record<string, string> };
  m.write({ '.sync.json': JSON.stringify({ ...state, pending: state.hashes }) });
  world.set({ version: 2, body: '' });
  let message = '';
  assert.throws(() => voiceSync('pull'), (error: Error) => { message = error.message; return true; });
  const result = run(/to publish it run: (.+)$/.exec(message)?.[1] ?? '');
  assert.equal(result.status, 0, `${message}\n${result.stderr}`);
  assert.equal(world.rules(), 'one\n');
});

test('--over-version without a whole number of 0 or more is a usage error and pushes nothing', t => {
  const run = awOnPath(t);
  const world = setup(t, files('one\n')); const m = world.machine('a'); m.use(); m.write(files('mine\n'));
  const root = join(m.dir, '..', '..');
  for (const value of ['', " ''", ' abc', ' -1', ' 1.5', ' 1e0', ' --allow-empty']) {
    const result = run(`aw voice push --data-dir '${join(root, 'a')}' --project-dir '${join(root, 'proj')}' --over-version${value}`);
    assert.equal(result.status, 2, value);
    assert.match(result.stderr, /--over-version needs a whole number of 0 or more/, value);
  }
  assert.equal(world.read().puts, 0);
});

test('a large store goes to Trove in pages under the limit and comes back without losing a character', t => {
  const world = setup(t); const a = world.machine('a'); a.use();
  const big = `${'שורה "מצוטטת" \\ עם לוכסן\n'.repeat(3000)}# Voice store 9/9\n`;
  a.write(files(big, { 'profile.json': JSON.stringify({ schemaVersion: 1, authorVoice: 'א'.repeat(40000) }) }));
  voiceSync('push');
  const pages = world.read().body.split(/^(?=# Voice store )/m);
  assert.ok(pages.length > 5);
  for (const page of pages) assert.ok(Buffer.byteLength(page) < 20_000, String(Buffer.byteLength(page)));
  const b = world.machine('b'); b.use(); voiceSync('pull');
  assert.equal(b.read('rules.md'), big);
  assert.equal(b.read('profile.json'), a.read('profile.json'));
});

test('the paged form reads pages joined without a line break, and refuses a missing page', () => {
  const json = JSON.stringify({ 'rules.md': 'א'.repeat(30000) });
  assert.equal(unpageStore(pageStore(json).replace(/\n\n(?=# )/g, '')), json);
  assert.equal(unpageStore(json), json);
  assert.throws(() => unpageStore(`${pageStore(json)}\nstray text`), /missing a page/);
  assert.throws(() => unpageStore(`# Voice store 1/1\n\n"${'a'.repeat(20000)}`), /missing a page/);
  assert.throws(() => unpageStore(pageStore(json).split(/^(?=# Voice store )/m).slice(1).join('')), /missing a page/);
});
