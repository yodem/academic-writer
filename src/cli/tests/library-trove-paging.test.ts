import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { TroveBackend } from '../src/library/backends.ts';
import { LibraryError } from '../src/library/types.ts';
import { readTroveItem } from '../src/voice.ts';
import { buildEvidence, __stubs } from '../src/evidence.ts';
import { __setTransport } from '../src/gemini.ts';
import { AwError } from '../src/ledger.ts';
import { setPathArguments } from '../src/paths.ts';

// A fake Trove: page 1 on its own, then 2-12 in ranges of 4, page 6 in two parts.
const PARTS: Record<number, string[]> = { 6: ['page six first half, ', 'page six second half'] };
const MARK: Record<number, string> = { 1: 'MARK-BEGIN', 7: 'MARK-MIDDLE', 12: 'MARK-END' };
const FAKE = `
const fs = require('node:fs');
const args = process.argv.slice(2);
const env = process.env;
if (env.FAKE_LOG) fs.appendFileSync(env.FAKE_LOG, args.join(' ') + '\\n');
if (args[0] === 'shelf') console.log('No active shelf');
else if (args[1] === 'toc') console.log('Book A\\nID: ' + args[2]);
else {
  const TOTAL = 12;
  const PARTS = ${JSON.stringify(PARTS)};
  const MARK = ${JSON.stringify(MARK)};
  const spec = args[args.indexOf('--pages') + 1];
  const asked = spec.split(',').flatMap((p) => { const [a, b] = p.split('-').map(Number); return Array.from({ length: (b || a) - a + 1 }, (_, i) => a + i); }).filter((n) => n <= TOTAL);
  let part = args.includes('--part') ? Number(args[args.indexOf('--part') + 1]) : 1;
  const pages = [];
  let next = null;
  for (let i = 0; i < asked.length; i += 1) {
    const n = asked[i];
    const rest = () => asked.slice(i).join(',');
    if (pages.length === 4) { next = { pages: rest() }; break; }
    const texts = PARTS[n] || [MARK[n] || 'text of page ' + n];
    pages.push({ pageNum: n, content: texts[part - 1], part, parts: texts.length });
    if (part < texts.length) { next = { pages: rest(), part: part + 1 }; break; }
    part = 1;
  }
  const first = asked[0];
  if (env.FAKE_LOOP && first > 1 && next) next = { pages: spec };
  if (env.FAKE_NO_FRAGMENT && next && next.part) next = { pages: asked.slice(asked.indexOf(6) + 1).join(',') };
  if (env.FAKE_SHORT && first > 1 && !args.includes('--part')) next = null;
  if (env.FAKE_PAGE_TWICE && first > 1 && !args.includes('--part')) pages.splice(1, 0, pages[0]);
  if (env.FAKE_PART_TWICE && args.includes('--part')) pages.splice(1, 0, pages[0]);
  const version = env.FAKE_CHANGED && first > 1 ? 8 : 7;
  console.log(JSON.stringify({ items: [{ id: args[2], title: 'Book A', version, pageCount: TOTAL, pages, next, truncated: !!env.FAKE_PREVIEW }] }));
}
`;
const EXPECTED = Array.from({ length: 12 }, (_, i) => PARTS[i + 1]?.join('') ?? MARK[i + 1] ?? `text of page ${i + 1}`);

function fake(extra: Record<string, string> = {}): { root: string; command: string; log: string; env: NodeJS.ProcessEnv } {
  const root = mkdtempSync(join(tmpdir(), 'aw-trove-paging-'));
  const command = join(root, 'trove');
  writeFileSync(command, `#!${process.execPath}\n${FAKE}`, 'utf8');
  chmodSync(command, 0o755);
  const log = join(root, 'calls.log');
  return { root, command, log, env: { ...process.env, FAKE_LOG: log, ...extra } };
}
const backend = (fx: ReturnType<typeof fake>): TroveBackend => new TroveBackend({ command: [fx.command], env: fx.env, timeoutMs: 20000 });

test('a whole book arrives complete: exact text, every page once, a page in two parts joined', async () => {
  const fx = fake();
  try {
    const read = await backend(fx).read('book-1', 'all');
    assert.deepEqual(read.pages.map((p) => p.page), Array.from({ length: 12 }, (_, i) => i + 1));
    assert.deepEqual(read.pages.map((p) => p.text), EXPECTED);
    assert.equal(read.pageCount, 12);
    const calls = readFileSync(fx.log, 'utf8').trim().split('\n');
    assert.ok(calls.every((line) => !line.includes(':all')), calls.join(' | '));
    assert.ok(calls.some((line) => line.includes('--part 2')));
  } finally { rmSync(fx.root, { recursive: true, force: true }); }
});

for (const [name, env, message] of [
  ['a repeated continuation', { FAKE_LOOP: '1' }, /twice/u],
  ['a missing fragment', { FAKE_NO_FRAGMENT: '1' }, /missing 6/u],
  ['a book that changes between calls', { FAKE_CHANGED: '1' }, /changed/u],
  ['fewer pages than the page count', { FAKE_SHORT: '1' }, /of 12 pages/u],
  ['a page delivered twice in a valid range', { FAKE_PAGE_TWICE: '1' }, /part 1 of page 2 came twice/u],
  ['a part delivered twice in a valid range', { FAKE_PART_TWICE: '1' }, /part 2 of page 6 came twice/u],
  ['a preview instead of the book', { FAKE_PREVIEW: '1' }, /preview/u],
] as const) {
  test(`${name} is an error, never a short book`, async () => {
    const fx = fake(env);
    try {
      await assert.rejects(backend(fx).read('book-1', 'all'), (error: unknown) => error instanceof LibraryError && message.test(error.message));
    } finally { rmSync(fx.root, { recursive: true, force: true }); }
  });
}

test('the voice store is read by the same loop', () => {
  const calls: string[][] = [];
  const item = (pages: unknown[], next: unknown) => JSON.stringify({ items: [{ version: 1, pageCount: 2, pages, next }] });
  const text = readTroveItem('v', (args) => {
    calls.push(args);
    return args.includes('1') ? item([{ pageNum: 1, content: '{"a":', part: 1, parts: 1 }], null) : item([{ pageNum: 2, content: '1}', part: 1, parts: 1 }], null);
  });
  assert.deepEqual(text, ['{"a":', '1}']);
  assert.ok(calls.every((args) => args[1] === 'read' && args.includes('--no-session')));
});

function project(extra: Record<string, string> = {}): { fx: ReturnType<typeof fake>; restore: () => void; evidence: string; data: string } {
  const fx = fake(extra);
  const saved = process.env.AW_TROVE_COMMAND;
  process.env.AW_TROVE_COMMAND = fx.command;
  setPathArguments(['--data-dir', join(fx.root, 'd'), '--project-dir', fx.root]);
  return {
    fx, data: join(fx.root, 'd'), evidence: join(fx.root, '.academic-helper', 'evidence.json'),
    restore: () => { __stubs({}); if (saved === undefined) delete process.env.AW_TROVE_COMMAND; else process.env.AW_TROVE_COMMAND = saved; rmSync(fx.root, { recursive: true, force: true }); },
  };
}

test('evidence reads a whole book, under a versioned cache name that old cut texts do not match', async () => {
  const p = project();
  let seen = '';
  __stubs({ extract: async (_id, text) => { seen = text; return { passages: [] }; } });
  try {
    const built = await buildEvidence({ sources: ['book-old'], runId: 'r' });
    for (const [index, text] of EXPECTED.entries()) assert.ok(seen.includes(`── Page ${index + 1} ──\n${text}`), `page ${index + 1}`);
    assert.match(readdirSync(join(p.data, 'sources'))[0] ?? '', /^book-old~r2@/u);
    assert.equal((built as { readVersion?: number }).readVersion, 2);
  } finally { p.restore(); }
});

test('a source over the input limit is split by pages, each sent once with its page number', async () => {
  const p = project();
  const limits = thresholds.evidence as { maxInputTokens: number };
  const saved = limits.maxInputTokens;
  __setTransport(async () => { throw new Error('not used'); });
  const pages = Array.from({ length: 8 }, (_, i) => `── Page ${i + 1} ──\nquote of page ${i + 1} ${'x'.repeat(600)}`);
  const sent: string[] = [];
  __stubs({ fetchCk: async () => pages.join('\n\n'), extract: async (id, text) => {
    sent.push(text);
    const page = /quote of page \d+/u.exec(text)![0];
    return { passages: [{ id: 'p', sourceId: id, locator: '1', quote: page, gloss: '', relevance: 1 }] };
  } });
  try {
    limits.maxInputTokens = 4000;
    const built = await buildEvidence({ sources: ['split-book'], runId: 'r' });
    assert.ok(sent.length > 1, String(sent.length));
    for (const page of pages) assert.equal(sent.filter((text) => text.includes(page)).length, 1);
    assert.equal(built.passages.length, sent.length);
  } finally { limits.maxInputTokens = saved; p.restore(); }
});

test('a page that alone is over the input limit is cut inside, and every piece keeps its banner', async () => {
  const p = project();
  const limits = thresholds.evidence as { maxInputTokens: number };
  const saved = limits.maxInputTokens;
  __setTransport(async () => { throw new Error('not used'); });
  const lines = Array.from({ length: 12 }, (_, i) => `line ${i + 1} ${'x'.repeat(600)}\n`);
  const sent: string[] = [];
  __stubs({ fetchCk: async () => `── Page 1 ──\n${lines.join('')}`, extract: async (_id, text) => { sent.push(text); return { passages: [] }; } });
  try {
    limits.maxInputTokens = 4000;
    await buildEvidence({ sources: ['one-page-book'], runId: 'r' });
    assert.ok(sent.length > 1, String(sent.length));
    for (const text of sent) assert.ok(text.startsWith('── Page 1 ──\n'), text.slice(0, 40));
    assert.equal(sent.map((text) => text.slice('── Page 1 ──\n'.length)).join(''), lines.join(''));
  } finally { limits.maxInputTokens = saved; p.restore(); }
});

test('a rerun after the dollar limit keeps the last complete evidence as the previous file', async () => {
  const p = project();
  const previous = join(p.fx.root, '.academic-helper', 'evidence.previous.json');
  __stubs({ extract: async () => ({ passages: [] }) });
  try {
    await buildEvidence({ sources: ['book-cap'], runId: 'r' });
    const original = readFileSync(p.evidence, 'utf8');
    __stubs({ extract: async () => { throw new AwError('CAP_REACHED', 'evidence.extract', 'limit'); } });
    const cut = await buildEvidence({ sources: ['book-cap'], runId: 'r2' });
    assert.ok(cut.incomplete);
    __stubs({ extract: async () => ({ passages: [] }) });
    await buildEvidence({ sources: ['book-cap'], runId: 'r3' });
    assert.equal(readFileSync(previous, 'utf8'), original);
  } finally { p.restore(); }
});

test('an interrupted extraction leaves the previous evidence; a finished one keeps a copy of it', async () => {
  const p = project();
  __stubs({ extract: async () => ({ passages: [] }) });
  try {
    await buildEvidence({ sources: ['book-int'], runId: 'r' });
    const first = readFileSync(p.evidence, 'utf8');
    __stubs({ extract: async () => { throw new Error('interrupted'); } });
    await assert.rejects(buildEvidence({ sources: ['book-int'], runId: 'r2' }), /interrupted/u);
    assert.equal(readFileSync(p.evidence, 'utf8'), first);
    __stubs({ extract: async () => ({ passages: [] }) });
    await buildEvidence({ sources: ['book-int', 'book-int2'], runId: 'r3' });
    const previous = join(p.fx.root, '.academic-helper', 'evidence.previous.json');
    assert.ok(existsSync(previous));
    assert.equal(readFileSync(previous, 'utf8'), first);
  } finally { p.restore(); }
});

test('a source with some passages is reported as unfinished, not as having none', async () => {
  const p = project();
  const limits = thresholds.evidence as { maxInputTokens: number };
  const saved = limits.maxInputTokens;
  __setTransport(async () => { throw new Error('not used'); });
  const pages = Array.from({ length: 8 }, (_, i) => `── Page ${i + 1} ──\nquote of page ${i + 1} ${'x'.repeat(600)}`);
  __stubs({ fetchCk: async () => pages.join('\n\n'), extract: async (id, text) => {
    if (!text.includes('quote of page 1 ')) throw new AwError('CAP_REACHED', 'evidence.extract', 'limit');
    return { passages: [{ id: 'p', sourceId: id, locator: '1', quote: 'quote of page 1', gloss: '', relevance: 1 }] };
  } });
  try {
    limits.maxInputTokens = 4000;
    const built = await buildEvidence({ sources: ['part-book'], runId: 'r' });
    assert.equal(built.passages.length, 1);
    assert.match(built.incomplete?.note ?? '', /did not finish for part-book/u);
    assert.doesNotMatch(built.incomplete?.note ?? '', /no passages/u);
  } finally { limits.maxInputTokens = saved; p.restore(); }
});

test('the temporary evidence file has its own name, so another build does not stand in the way', async () => {
  const p = project();
  __stubs({ extract: async () => ({ passages: [] }) });
  try {
    mkdirSync(`${p.evidence}.tmp`, { recursive: true });
    await buildEvidence({ sources: ['book-tmp'], runId: 'r' });
    assert.ok(existsSync(p.evidence));
    assert.deepEqual(readdirSync(join(p.fx.root, '.academic-helper')).filter((name) => name.endsWith('.tmp')), ['evidence.json.tmp']);
  } finally { p.restore(); }
});
