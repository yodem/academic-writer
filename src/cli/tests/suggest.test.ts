// `aw suggest` run end to end on an invented Hebrew article with footnotes: the drafts become a Word file through
// `aw docx`'s own code, and the real Word engine writes the tracked suggestions and comments.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { loadState, markFile, openStore, returnTo, statusOf } from '../src/comments.ts';
import { generateDocx } from '../src/docx.ts';
import { setPathArguments } from '../src/paths.ts';
import { dumpArticle } from '../src/review-run.ts';
import { changesBetween, compare, extractText, finish, freeWordName, paragraphChanges, recordAudit, runSuggestCli, separateDraftTags, separateTags } from '../src/suggest.ts';
import { __stubs, synthesizeAll } from '../src/synthesize.ts';

const repo = join(import.meta.dirname, '..', '..', '..', '..', '..'); // from dist-test/cli/tests
process.env.CLAUDE_PLUGIN_ROOT = join(repo, 'src');

const P1 = 'המשורר כתב את שיריו בלילה.[^a] עוד נשוב לכך.';
const P2 = 'הדפוס הראשון ראה אור בעיר הנמל,, ואיש לא ציין זאת.[^b]';
const DRAFT = `${P1}\n\n${P2}\n\n[^a]: ראו כהן, שירי לילה, עמ' 12.\n[^b]: לוי, תולדות הדפוס, עמ' 40.\n`;

/** The text of each body paragraph with every tracked change undone or done, footnote marks shown as ^. */
const PARTS = `
import json, sys, zipfile
from lxml import etree
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
root = etree.fromstring(zipfile.ZipFile(sys.argv[1]).read('word/document.xml'))
drop = 'ins' if sys.argv[2] == 'reject' else 'del'
out = []
for p in root.iter(W + 'p'):
    text = ''
    for el in p.iter(W + 't', W + 'delText', W + 'footnoteReference'):
        if any(a.tag == W + drop for a in el.iterancestors()):
            continue
        text += '^' if el.tag == W + 'footnoteReference' else (el.text or '')
    out.append(text)
print(json.dumps(out))
`;
function texts(docx: string, mode: 'accept' | 'reject'): string[] {
  const run = spawnSync('python3', ['-c', PARTS, docx, mode], { encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
  assert.equal(run.status, 0, run.stderr);
  return JSON.parse(run.stdout) as string[];
}
const part = (docx: string, name: string): string => spawnSync('python3', ['-I', '-c', 'import sys,zipfile; sys.stdout.buffer.write(zipfile.ZipFile(sys.argv[1]).read(sys.argv[2]))', docx, name], { encoding: 'utf8' }).stdout;

function project(draft = DRAFT): { root: string; outline: string; word: string } {
  const root = join(mkdtempSync(join(tmpdir(), 'aw-suggest-')), 'proj');
  mkdirSync(join(root, '.academic-helper', 'drafts'), { recursive: true });
  mkdirSync(join(root, 'articles'));
  writeFileSync(join(root, '.academic-helper', 'drafts', 'u1.md'), draft);
  const outline = join(root, '.academic-helper', 'outline.json');
  writeFileSync(outline, JSON.stringify({ title: 'שירי לילה', thesis: 'טענה', units: [{ id: 'u1' }] }));
  setPathArguments(['--data-dir', join(root, '..', 'data'), '--project-dir', root]);
  return { root, outline, word: join(root, 'articles', 'shir.docx') };
}
const docx = (at: { root: string; outline: string; word: string }, out = at.word): void => { generateDocx({ outlinePath: at.outline, runId: 'w1', out, projectDir: at.root, dataDir: at.root, pluginRoot: join(repo, 'src') }); };
const draftOf = (root: string): string => readFileSync(join(root, '.academic-helper', 'drafts', 'u1.md'), 'utf8');

test('the changes are word sized, keep a word of the old text, and never cross a footnote mark', () => {
  assert.deepEqual(changesBetween('א ב ג', 'א ב ג'), []);
  assert.deepEqual(changesBetween('אבג דהו זחט', 'אבג חדש זחט'), [{ start: 4, end: 7, replacement: 'חדש' }]);
  assert.deepEqual(changesBetween('אבג דהו', 'אבג חדש דהו'), [{ start: 0, end: 4, replacement: 'אבג חדש ' }]);
  assert.equal(changesBetween('', 'חדש'), null);
  const changes = paragraphChanges('אאא בבב גגג', [7], ['אאא חחח', ' טטט'])!;
  assert.deepEqual(changes, [{ start: 4, end: 7, replacement: 'חחח' }, { start: 8, end: 11, replacement: 'טטט' }]);
  assert.equal(paragraphChanges('אאא בבב', [3], ['אאא בבב']), null);
});

test('synthesis, punctuation and audit notes become suggestions and comments; rejecting all gives the draft', async () => {
  const at = project();
  __stubs({ gen: async () => [
    { unitId: 'u1', paragraphIndex: 0, before: `${P1}`, after: 'המשורר חיבר את שיריו בלילה.[^a] לכך עוד נשוב בהמשך.', reason: 'מעבר חלק יותר' },
    { unitId: 'u1', paragraphIndex: 1, before: 'טקסט אחר', after: 'לא יוחל', reason: 'לא תואם' },
  ] });
  await synthesizeAll({ runId: 'w1' });
  const audit = recordAudit(at.root, 'w1', 'u1', { results: [
    { paragraphIndex: 0, verdict: 'PASS', feedback: 'ok', taggedText: `${P1} [NEEDS REVIEW: year]` },
    { paragraphIndex: 1, verdict: 'FAIL', feedback: 'no source supports the claim', taggedText: null },
  ] });
  assert.equal(audit.notes, 2);
  assert.deepEqual(audit.unanswered, []);
  assert.equal(draftOf(at.root), DRAFT);
  docx(at);
  const drafted = texts(at.word, 'reject');

  const result = finish(openStore(at.root, at.word), 'w1');
  assert.equal(draftOf(at.root), DRAFT);
  assert.ok(result.word.endsWith('shir.review-1.docx'), result.word);
  const made = join(at.root, result.word);
  assert.deepEqual(texts(made, 'reject'), drafted);
  const accepted = texts(made, 'accept').join('\n');
  assert.match(accepted, /המשורר חיבר את שיריו בלילה\.?\^\.? לכך עוד נשוב בהמשך\./u);
  assert.match(accepted, /בעיר הנמל, ואיש/u);
  assert.doesNotMatch(accepted, /NEEDS REVIEW|לא יוחל/u);
  assert.equal(accepted.split('^').length - 1, 2);
  const comments = part(made, 'word/comments.xml');
  assert.match(comments, /Editor \(Claude\)/u);
  assert.match(comments, /Citations \(Claude\)/u);
  assert.match(comments, /NEEDS REVIEW: year/u);
  assert.match(comments, /no source supports the claim/u);
  assert.match(comments, /מעבר חלק יותר/u);
  assert.doesNotMatch(part(made, 'word/document.xml'), /NEEDS REVIEW/u);
  assert.equal(result.notApplied.length, 1);
  assert.match(result.notApplied[0]!.what, /לא תואם/u);
  // no suggestion spans a footnote mark
  for (const one of part(made, 'word/document.xml').match(/<w:del [\s\S]*?<\/w:del>/gu) ?? []) assert.doesNotMatch(one, /footnoteReference/u);
  assert.equal(finish(openStore(at.root, at.word), 'w1').wrote, false);
});

test('a paragraph the auditor left out or judged twice is named and gets a note, never a silent pass', () => {
  const at = project();
  const pass = (paragraphIndex: number) => ({ paragraphIndex, verdict: 'PASS', feedback: 'ok', taggedText: null });
  const left = recordAudit(at.root, 'w1', 'u1', { results: [pass(0)] });
  assert.deepEqual(left.unanswered, [1]);
  assert.equal(left.notes, 1);
  const twice = recordAudit(at.root, 'w1', 'u1', { results: [pass(0), pass(1), { ...pass(1), verdict: 'FAIL' }] });
  assert.deepEqual(twice.unanswered, [1]);
  assert.equal(twice.notes, 1);
  // the second, whole answer takes the place of the note
  const whole = recordAudit(at.root, 'w1', 'u1', { results: [pass(0), pass(1)] });
  assert.deepEqual([whole.unanswered, whole.notes], [[], 0]);
});

test('a tag that reached a draft is moved to the notes, and the listed fixes are suggestions', () => {
  const at = project(`${P1} [NEEDS REVIEW: unresolved after rewrite]\n\n[^a]: הערה\n`);
  assert.equal(separateDraftTags(at.root, 'w1', ['u1']), 1);
  assert.doesNotMatch(draftOf(at.root), /NEEDS REVIEW/u);
  assert.deepEqual(separateTags('א [NEEDS REVIEW: source for "[x] y"] ב'), { text: 'א ב', tags: [{ at: 1, body: 'NEEDS REVIEW: source for "[x] y"' }] });
  docx(at);
  const result = finish(openStore(at.root, at.word), 'w1', [{ quote: 'עוד נשוב', replacement: 'עוד נחזור', reason: 'מילה מדויקת' }, { quote: 'אין כזה', replacement: 'x', reason: 'r' }]);
  const made = join(at.root, result.word);
  assert.match(texts(made, 'accept').join('\n'), /עוד נחזור לכך/u);
  assert.match(part(made, 'word/comments.xml'), /unresolved after rewrite/u);
  assert.deepEqual(result.notApplied.map((item) => item.what), ['אין כזה']);
});

test('an edit of the current Word file becomes suggestions with the instruction as their reason', () => {
  const at = project();
  docx(at);
  const store = openStore(at.root, at.word);
  const old = join(at.root, '.academic-helper', 'edit', 'old.md');
  assert.equal(extractText(store, old).word, 'articles/shir.docx');
  const given = readFileSync(old, 'utf8');
  assert.match(given, /בלילה\S*\[\^w1\]/u);
  assert.match(given, /^\[\^w1\]: ראו כהן/mu);
  const now = `${old}.new`;
  writeFileSync(now, given.replace('המשורר כתב', 'הפייטן כתב').replace('ואיש לא ציין זאת', 'ואיש לא העיר על כך'));
  const before = texts(at.word, 'reject');
  const bytes = readFileSync(at.word);

  const result = compare(store, { old, now, instruction: 'לדייק את הלשון' });
  assert.deepEqual(readFileSync(at.word), bytes);
  assert.equal(draftOf(at.root), DRAFT);
  assert.equal(result.suggestions, 2);
  assert.deepEqual(result.notApplied, []);
  const made = join(at.root, result.word);
  assert.deepEqual(texts(made, 'reject'), before);
  assert.match(texts(made, 'accept').join('\n'), /הפייטן כתב[\s\S]*ואיש לא העיר על כך/u);
  assert.match(part(made, 'word/comments.xml'), /לדייק את הלשון/u);
  assert.equal([...loadState(store).comments.values()].every((c) => c.reviewer === 'editor' && c.status === 'suggested'), true);
});

test('a failed audit keeps the new wording out, and a new paragraph is a comment, never a silent change', () => {
  const at = project();
  docx(at);
  const store = openStore(at.root, at.word);
  const old = join(at.root, 'old.md');
  extractText(store, old);
  const given = readFileSync(old, 'utf8');
  const now = join(at.root, 'new.md');
  writeFileSync(now, given.replace('המשורר כתב', 'הפייטן כתב'));
  const failed = compare(store, { old, now, instruction: 'לשנות', audit: { results: [{ paragraphIndex: 2, verdict: 'PASS', feedback: '', taggedText: null }, { paragraphIndex: 0, verdict: 'PASS', feedback: '', taggedText: null }] } });
  assert.equal(failed.suggestions, 1);
  const again = join(at.root, 'old2.md');
  extractText(store, again);
  writeFileSync(now, readFileSync(again, 'utf8').replace(/הדפוס הראשון/u, 'פסקה חדשה לגמרי.\n\nהדפוס השני'));
  const split = compare(store, { old: again, now, instruction: 'לפצל' });
  assert.equal(split.suggestions, 0);
  assert.equal(split.notApplied.length, 1);
  const made = join(at.root, split.word);
  assert.match(part(made, 'word/comments.xml'), /פסקה חדשה לגמרי/u);
  const latest = join(at.root, 'old3.md');
  extractText(store, latest);
  writeFileSync(now, readFileSync(latest, 'utf8').replace('הדפוס הראשון', 'הדפוס השלישי'));
  const row = dumpArticle(made).filter((item) => item.text.trim()).findIndex((item) => item.text.includes('הדפוס'));
  const stopped = compare(store, { old: latest, now, instruction: 'לשנות', audit: { results: [{ paragraphIndex: row, verdict: 'FAIL', feedback: 'the page does not say this', taggedText: null }] } });
  assert.equal(stopped.suggestions, 0);
  assert.doesNotMatch(texts(join(at.root, stopped.word), 'accept').join('\n'), /השלישי/u);
  assert.match(part(join(at.root, stopped.word), 'word/comments.xml'), /the page does not say this/u);
});

test('a Word file that leads outside the project is never opened', { skip: process.platform === 'win32' && 'links need rights on Windows' }, () => {
  const at = project();
  docx(at);
  const store = openStore(at.root, at.word);
  const outside = join(mkdtempSync(join(tmpdir(), 'aw-outside-')), 'shir.docx');
  renameSync(at.word, outside);
  symlinkSync(outside, at.word);
  const before = readFileSync(outside);
  assert.throws(() => extractText(store, join(at.root, 'old.md')), /not inside the project folder/u);
  assert.throws(() => finish(store, 'w1'), /not inside the project folder/u);
  assert.deepEqual(readFileSync(outside), before);
  assert.equal(existsSync(join(at.root, 'old.md')), false);
});

test('nothing is written when the folder of the article leads outside the project', { skip: process.platform === 'win32' && 'links need rights on Windows' }, () => {
  const at = project();
  docx(at);
  const outside = mkdtempSync(join(tmpdir(), 'aw-outside-'));
  symlinkSync(outside, join(at.root, 'away'));
  // the review recorded the Word file that is inside the project; the article is named in the linked folder
  const store = openStore(at.root, join(at.root, 'away', 'shir.md'));
  markFile(store, at.word);
  assert.throws(() => finish(store, 'w1', [{ quote: 'עוד נשוב', replacement: 'עוד נחזור', reason: 'מילה' }]), /not inside the project folder/u);
  assert.deepEqual(readdirSync(outside), []);
});

test('a Word name that is used is never taken again', () => {
  const at = project();
  assert.equal(freeWordName(at.root, at.word), at.word);
  docx(at);
  const second = join(at.root, 'articles', 'shir-2.docx');
  assert.equal(freeWordName(at.root, at.word), second);
  writeFileSync(join(at.root, 'articles', 'shir-2.review-1.docx'), '');
  assert.equal(freeWordName(at.root, at.word), join(at.root, 'articles', 'shir-3.docx'));
  assert.equal(freeWordName(at.root, join(at.root, 'articles', 'shir.review-1.docx')), join(at.root, 'articles', 'shir-3.docx'));
  assert.equal(existsSync(second), false);
});

/** What a command prints and its exit code. */
function cli(args: string[]): { code: number; out: string; err: string } {
  const said = { out: '', err: '' }; const { stdout, stderr } = process; const [write, warn] = [stdout.write, stderr.write];
  stdout.write = ((text: string) => { said.out += text; return true; }) as typeof stdout.write; stderr.write = ((text: string) => { said.err += text; return true; }) as typeof stderr.write;
  try { return { code: runSuggestCli(args), ...said }; } finally { stdout.write = write; stderr.write = warn; }
}
test('with the latest copy missing, suggest asks which file holds and reads no decision from the other', () => {
  const at = project();
  docx(at);
  const store = openStore(at.root, at.word);
  rmSync(join(at.root, finish(store, 'w1').word));
  const before = readFileSync(join(store.folder, 'events.jsonl'));
  const text = ['text', '--article', 'articles/shir.docx', '--out', 'old.md'];
  const asked = cli(text);
  assert.equal(asked.code, 0, asked.err);
  assert.deepEqual({ ...JSON.parse(asked.out) as object, why: '' }, { choose: true, current: 'articles/shir.review-1.docx', currentIsThere: false, given: 'articles/shir.docx', why: '' });
  assert.equal(existsSync(join(at.root, 'old.md')), false);
  assert.throws(() => extractText(store, join(at.root, 'old.md')), /it is not there/u);
  assert.deepEqual(readFileSync(join(store.folder, 'events.jsonl')), before);
  const taken = cli([...text, '--take', 'given']);
  assert.equal(taken.code, 0, taken.err);
  assert.equal((JSON.parse(taken.out) as { word: string }).word, 'articles/shir.docx');
  assert.deepEqual(loadState(store).rejected, []);
  assert.deepEqual([...loadState(store).comments.values()].map((c) => c.status), ['open']);
});

test('no name and no link leads a write of suggest out of its folder', { skip: process.platform === 'win32' && 'links need rights on Windows' }, () => {
  const at = project();
  docx(at);
  for (const name of ['../../../x', '..', '.x', 'a/b', '-x', '', 'x.']) {
    assert.throws(() => recordAudit(at.root, 'w1', name, { results: [] }), /cannot be the name of a unit/u, name);
    assert.throws(() => recordAudit(at.root, name, 'u1', { results: [] }), /cannot be the name of a run/u, name);
  }
  const mine = join(at.root, 'mine.md'); writeFileSync(mine, 'mine');
  const store = openStore(at.root, at.word);
  symlinkSync(mine, join(at.root, 'old.md'));
  assert.throws(() => extractText(store, join(at.root, 'old.md')), /is a link/u);
  const notes = join(at.root, 'notes.json'); writeFileSync(notes, '{"notes":[]}');
  symlinkSync(notes, join(at.root, '.academic-helper', 'runs', 'w1', 'audit-notes.json'));
  assert.throws(() => recordAudit(at.root, 'w1', 'u1', { results: [{ paragraphIndex: 0, verdict: 'FAIL', feedback: 'x' }] }), /a link there leads somewhere else/u);
  assert.equal(readFileSync(notes, 'utf8'), '{"notes":[]}');
  const draft = join(at.root, '.academic-helper', 'drafts', 'u1.md');
  renameSync(draft, `${draft}.kept`); writeFileSync(mine, `${DRAFT.replace('לכך.', 'לכך. [NEEDS REVIEW: x]')}`); symlinkSync(mine, draft);
  const before = readFileSync(mine);
  assert.throws(() => separateDraftTags(at.root, 'w2', ['u1']), /a link there leads somewhere else/u);
  assert.deepEqual(readFileSync(mine), before);
});

/** The author adds a comment in Word. */
function authorWrites(at: { root: string; word: string }, quote: string, body: string): void {
  const list = join(at.root, 'list.json'); const out = join(at.root, 'out.docx');
  const p = dumpArticle(at.word).find((row) => row.part === 'body' && row.text.includes(quote))!.p;
  writeFileSync(list, JSON.stringify({ v: 1, suggestions: [], replies: [], resolved: [], comments: [{ id: 'c-000000000001', author: 'Dana', part: 'body', p, quote, occurrence: 1, body }] }));
  const run = spawnSync('python3', [join(repo, 'src', 'scripts', 'docx_review.py'), 'apply', at.word, list, out], { encoding: 'utf8' });
  assert.equal(run.status, 0, run.stderr);
  rmSync(at.word); copyFileSync(out, at.word); rmSync(out);
}
test('the comments that are in the Word file before its first suggestion are read before the file counts as known', () => {
  const at = project(); docx(at);
  authorWrites(at, 'עוד נשוב', 'למה כאן?');
  const store = openStore(at.root, at.word);
  assert.equal(finish(store, 'w1', [{ quote: 'ואיש לא', replacement: 'ואף אחד לא', reason: 'לשון' }]).wrote, true);
  assert.ok([...loadState(store).comments.values()].some((c) => c.reviewer === 'author' && c.body === 'למה כאן?'));
});
test('a file the article goes back to is not taken for read when the author worked in it since', () => {
  const at = project(); docx(at);
  const store = openStore(at.root, at.word);
  finish(store, 'w1', [{ quote: 'ואיש לא', replacement: 'ואף אחד לא', reason: 'לשון' }]);
  authorWrites(at, 'עוד נשוב', 'למה כאן?');
  assert.equal(returnTo(store, at.word), true);
  assert.deepEqual([statusOf(store).file!.path, statusOf(store).file!.matches], ['articles/shir.docx', false]);
  extractText(store, join(at.root, 'old.md'));
  assert.equal(statusOf(store).file!.matches, true);
  assert.ok([...loadState(store).comments.values()].some((c) => c.body === 'למה כאן?'));
});
