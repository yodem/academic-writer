import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { Library } from '../src/library/adapter.ts';
import { TroveBackend } from '../src/library/backends.ts';
import { runCommand } from '../src/library/exec.ts';
import { runCapture } from '../src/library/index-cmd.ts';
import { LibraryError } from '../src/library/types.ts';

// A fake `trove`: each read gives one page after FAKE_DELAY ms and names the next one, up to page FAKE_LAST.
// With FAKE_STUCK it never answers, ignores SIGTERM, starts a child of its own and writes both process ids there.
const FAKE = `
const fs = require('node:fs');
const args = process.argv.slice(2);
if (process.env.FAKE_LOG) fs.appendFileSync(process.env.FAKE_LOG, args.join(' ') + '\\n');
if (process.env.FAKE_STUCK) {
  process.on('SIGTERM', () => {});
  const child = require('node:child_process').spawn(process.execPath, ['-e', 'setTimeout(() => {}, 30000)'], { stdio: 'ignore' });
  fs.writeFileSync(process.env.FAKE_STUCK, process.pid + ' ' + child.pid);
  setTimeout(() => {}, 30000);
} else if (args[1] === 'toc') console.log('Book A\\nID: T-A');
else {
  const last = Number(process.env.FAKE_LAST);
  const from = args.includes('--pages') ? parseInt(args[args.indexOf('--pages') + 1], 10) : 1;
  setTimeout(() => {
    process.stdout.write('Book A\\nT-A | ' + last + ' pages\\n── Page ' + from + ' ──\\ntext p' + from + '\\n'
      + (from < last ? 'Next: trove items read T-A --pages ' + (from + 1) + '-' + last + '\\n' : ''));
  }, Number(process.env.FAKE_DELAY || 0));
}
`;

const posixOnly = { skip: process.platform === 'win32' ? 'POSIX signals and shebang scripts' : false };

function fixture(extra: Record<string, string>): { root: string; fake: string; log: string; pids: string; env: NodeJS.ProcessEnv; cleanup: () => void } {
  const root = mkdtempSync(join(tmpdir(), 'aw-deadline-'));
  mkdirSync(join(root, '.academic-helper'));
  const fake = join(root, 'trove');
  writeFileSync(fake, `#!${process.execPath}\n${FAKE}`, 'utf8');
  chmodSync(fake, 0o755);
  const log = join(root, 'calls.log');
  const pids = join(root, 'pids');
  const env: NodeJS.ProcessEnv = { ...process.env, AW_TROVE_COMMAND: fake, AW_LIBRARY_PASS_ENV: 'FAKE_LOG,FAKE_DELAY,FAKE_LAST,FAKE_STUCK', FAKE_LOG: log, ...extra };
  const cleanup = (): void => {
    for (const pid of stuckPids(pids)) { try { process.kill(pid, 'SIGKILL'); } catch { /* already gone */ } }
    rmSync(root, { recursive: true, force: true });
  };
  return { root, fake, log, pids, env, cleanup };
}

const stuckPids = (file: string): number[] => existsSync(file) ? readFileSync(file, 'utf8').split(' ').map(Number).filter((pid) => pid > 0) : [];
const calls = (log: string): number => readFileSync(log, 'utf8').split('\n').filter(Boolean).length;
const sleep = (ms: number): Promise<void> => new Promise((done) => { setTimeout(done, ms); });
const alive = (pid: number): boolean => {
  try { process.kill(pid, 0); } catch { return false; }
  try { return !/\) Z /u.test(readFileSync(`/proc/${pid}/stat`, 'utf8')); } catch { return true; }
};
async function until(check: () => boolean, what: string): Promise<void> {
  for (let step = 0; step < 200; step += 1) { if (check()) return; await sleep(25); }
  assert.fail(`timed out waiting for ${what}`);
}
async function fails(promise: Promise<unknown>): Promise<LibraryError> {
  try { await promise; } catch (error) { assert.ok(error instanceof LibraryError, String(error)); return error; }
  assert.fail('expected the read to fail, not to return');
}

test('the total read limits are clearly larger than the per-call ones', () => {
  const limits = thresholds.library.timeoutMs;
  assert.ok(limits.readTotal >= 3 * limits.primary);
  assert.ok(limits.readAllTotal >= 3 * limits.readAll);
});

for (const [name, pages] of [['whole-book read', 'all'], ['page read', Array.from({ length: 1000 }, (_, i) => i + 1)]] as const) {
  test(`a slow Trove that keeps naming a next page stops the ${name} at the total limit`, posixOnly, async () => {
    const fx = fixture({ FAKE_DELAY: '100', FAKE_LAST: '1000' });
    try {
      const trove = new TroveBackend({ command: [fx.fake], env: fx.env, timeoutMs: 10000, readTotalMs: 2500, readAllTotalMs: 2500 });
      const started = Date.now();
      const error = await fails(trove.read('T-A', pages === 'all' ? 'all' : [...pages]));
      assert.ok(Date.now() - started < 5000);
      assert.equal(error.code, 'timeout');
      assert.match(error.message, /took too long: gave up after \d+ seconds? and \d+ trove calls?/u);
      const counted = Number(/and (\d+) trove call/u.exec(error.message)?.[1]);
      // The call that was cut off may have been stopped before it wrote its log line.
      assert.ok(counted > 1 && (counted === calls(fx.log) || counted === calls(fx.log) + 1), `${counted} vs ${calls(fx.log)}`);
    } finally { fx.cleanup(); }
  });
}

test('the total limit also cuts off the call that is running', posixOnly, async () => {
  const fx = fixture({ FAKE_DELAY: '20000', FAKE_LAST: '3' });
  try {
    const trove = new TroveBackend({ command: [fx.fake], env: fx.env, timeoutMs: 20000, readAllTotalMs: 400 });
    const started = Date.now();
    const error = await fails(trove.read('T-A', 'all'));
    assert.ok(Date.now() - started < 5000);
    assert.match(error.message, /took too long.*and 1 trove call,/u);
  } finally { fx.cleanup(); }
});

test('a healthy read of many calls returns every page', posixOnly, async () => {
  const fx = fixture({ FAKE_LAST: '8' });
  try {
    const read = await new TroveBackend({ command: [fx.fake], env: fx.env, timeoutMs: 10000 }).read('T-A', 'all');
    assert.deepEqual(read.pages.map((page) => page.page), [1, 2, 3, 4, 5, 6, 7, 8]);
    assert.equal(calls(fx.log), 8);
  } finally { fx.cleanup(); }
});

test('the per-call limit still works on its own', posixOnly, async () => {
  const fx = fixture({ FAKE_DELAY: '20000', FAKE_LAST: '3' });
  try {
    const error = await fails(new TroveBackend({ command: [fx.fake], env: fx.env, timeoutMs: 200 }).read('T-A', 'all'));
    assert.equal(error.code, 'timeout');
    assert.match(error.message, /did not answer within 200 ms/u);
  } finally { fx.cleanup(); }
});

test('AW_LIBRARY_TOTAL_TIMEOUT_MS sets the total of a Library read', posixOnly, async () => {
  const fx = fixture({ FAKE_DELAY: '100', FAKE_LAST: '1000', AW_LIBRARY_TOTAL_TIMEOUT_MS: '600' });
  try {
    const error = await fails(new Library(fx.root, fx.env).read({ source: 'T-A', all: true }));
    assert.match(error.message, /took too long/u);
  } finally { fx.cleanup(); }
});

test('signal handlers are there only while a command runs', async () => {
  const counts = (): number[] => ['SIGINT', 'SIGTERM', 'SIGHUP'].map((signal) => process.listenerCount(signal));
  const before = counts();
  const running = runCommand([process.execPath], ['-e', 'setTimeout(() => {}, 200)'], { timeoutMs: 10000, maxBuffer: 1024 });
  assert.deepEqual(counts(), before.map((count) => count + 1));
  await running;
  assert.deepEqual(counts(), before);
});

test('with another handler for the signal, the commands are stopped and that handler decides about exiting', posixOnly, async () => {
  const fx = fixture({});
  const first = join(fx.root, 'first');
  const second = join(fx.root, 'second');
  let handled = 0;
  try {
    process.once('SIGHUP', () => { handled += 1; });
    const running = fails(runCommand([fx.fake], [], { timeoutMs: 20000, maxBuffer: 1024, env: { ...fx.env, FAKE_STUCK: first } }));
    const captured = runCapture([fx.fake], [], { timeoutMs: 20000, maxBuffer: 1024, env: { ...fx.env, FAKE_STUCK: second } });
    await until(() => stuckPids(first).length === 2 && stuckPids(second).length === 2, 'the fake commands');
    process.emit('SIGHUP', 'SIGHUP');
    assert.equal((await running).code, 'exit');
    await captured;
    assert.equal(handled, 1);
    await until(() => [...stuckPids(first), ...stuckPids(second)].every((pid) => !alive(pid)), 'the commands to stop');
  } finally {
    for (const pid of [...stuckPids(first), ...stuckPids(second)]) { try { process.kill(pid, 'SIGKILL'); } catch { /* gone */ } }
    fx.cleanup();
  }
});

async function buildAw(root: string): Promise<string> {
  let dir = dirname(fileURLToPath(import.meta.url));
  while (!existsSync(join(dir, 'src', 'main.ts')) && dirname(dir) !== dir) dir = dirname(dir);
  const { build } = createRequire(import.meta.url)('esbuild') as typeof import('esbuild');
  const outfile = join(root, 'aw.mjs');
  await build({
    entryPoints: [join(dir, 'src', 'main.ts')], outfile, bundle: true, platform: 'node', target: 'node20', format: 'esm', loader: { '.md': 'text' }, logLevel: 'silent',
    banner: { js: "import { createRequire as __awCreateRequire } from 'node:module'; const require = __awCreateRequire(import.meta.url);" },
  });
  return outfile;
}

test('a stopped aw stops the trove it started and exits with the signal code', posixOnly, async () => {
  const scratch = mkdtempSync(join(tmpdir(), 'aw-deadline-bundle-'));
  try {
    const aw = await buildAw(scratch);
    for (const [signal, code] of [['SIGTERM', 143], ['SIGINT', 130], ['SIGHUP', 129]] as const) {
      const fx = fixture({});
      const child = spawn(process.execPath, [aw, 'library', 'read', '--source', 'T-A', '--pages', '1', '--project-dir', fx.root], { stdio: 'ignore', env: { ...fx.env, FAKE_STUCK: fx.pids } });
      try {
        const exited = new Promise<number | null>((done) => { child.on('exit', (status) => done(status)); });
        await until(() => stuckPids(fx.pids).length === 2, 'the fake trove');
        child.kill(signal);
        assert.equal(await Promise.race([exited, sleep(5000).then(() => -1)]), code, signal);
        await until(() => stuckPids(fx.pids).every((pid) => !alive(pid)), `the trove processes after ${signal}`);
      } finally { child.kill('SIGKILL'); fx.cleanup(); }
    }
  } finally { rmSync(scratch, { recursive: true, force: true }); }
});
