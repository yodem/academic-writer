import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, utimesSync, writeFileSync } from 'node:fs';
import { hostname, tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  addComments, checkComment, computeState, importRead, knownForRead, loadState, markApplied, markFile, markReviewer, markVerdicts, MovedOn, nextReviewFile, openStore, pending,
  quotationSpans, readEvents, recordRevision, requireCurrent, respond, restsOnSource, reviewFolder, runCommentsCli, shapeProblems, statusOf, textsOf, withStoreLock,
  type ApplyResult, type NewComment, type Outcome, type Paragraph, type ReadResult, type Store, type StoredComment,
} from '../src/comments.js';
import { protectedSpans } from '../src/review.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };

const fixtures = join(process.cwd(), '..', '..', 'tests', 'fixtures', 'review');
const paragraphs = JSON.parse(readFileSync(join(fixtures, 'paragraphs.json'), 'utf8')) as Paragraph[];
const samples = JSON.parse(readFileSync(join(fixtures, 'comments.json'), 'utf8')) as { valid: NewComment[]; invalid: { code: string; comment: unknown }[] };
const texts = textsOf(paragraphs);
const sha = (data: string): string => createHash('sha256').update(data).digest('hex');
const by = (reviewer: string): NewComment => samples.valid.find((c) => c.reviewer === reviewer && c.kind === 'problem') as NewComment;

function setup(name = 'הגן הנעול.docx'): Store {
  const project = mkdtempSync(join(tmpdir(), 'aw-comments-'));
  writeFileSync(join(project, name), 'word v0');
  return openStore(project, name);
}
const eventsFile = (store: Store): string => join(store.folder, 'events.jsonl');
const lines = (store: Store): string[] => readFileSync(eventsFile(store), 'utf8').split('\n').filter(Boolean);
const only = (store: Store, id: string): StoredComment => loadState(store).comments.get(id) as StoredComment;
function addOne(store: Store, comment: NewComment): string {
  const { added, refused } = addComments(store, [comment], texts);
  assert.deepEqual(refused, []);
  return added[0];
}
/** A Word file as the engine would leave it, and the result it reports. */
function applied(store: Store, round: number, written: Partial<ApplyResult['written'][number]>[], skipped: ApplyResult['skipped'] = []): ApplyResult {
  const out = `הגן הנעול.review-${round}.docx`;
  writeFileSync(join(store.project, out), `word v${round}`);
  return {
    v: 1, wrote: true, out, sha256: sha(`word v${round}`), skipped,
    written: written.map((item, i) => ({ id: '', wordId: String(i + 1), paraId: `0000000${i + 1}`, revisionIds: [], replies: [], resolved: false, author: 'Grammar (Claude)', date: '2027-01-01T10:00:00Z', ...item })),
  };
}
const thread = (over: Partial<ReadResult['threads'][number]>): ReadResult['threads'][number] => ({
  id: null, wordId: '1', paraId: '00000001', parent: null, author: 'חוקרת', date: '2027-01-02T10:00:00Z', body: 'למה?', part: 'body', p: 1, quote: 'תמיד', resolved: false, replies: [], ...over,
});
const answer = (body: string, over = {}): ReadResult['threads'][number]['replies'][number] => ({ wordId: '9', paraId: '000000AA', parent: '1', author: 'חוקרת', date: '2027-01-02T11:00:00Z', body, own: false, ...over });
function read(store: Store, over: Partial<ReadResult>): ReadResult {
  const file = loadState(store).file?.path ?? store.article;
  return { v: 1, sha256: sha(readFileSync(join(store.project, file), 'utf8')), threads: [], suggestions: [], missing: [], ...over };
}
const edited = (change: (rows: Paragraph[]) => Paragraph[]): Paragraph[] => change(structuredClone(paragraphs));
const withText = (p: number, from: string, to: string): Paragraph[] => edited((rows) => rows.map((row) => row.part === 'body' && row.p === p ? { ...row, text: row.text.replace(from, to) } : row));
/** `count` new paragraphs at the top, so every body paragraph moves down. */
const shifted = (count: number): Paragraph[] => edited((rows) => [
  ...Array.from({ length: count }, (_, p): Paragraph => ({ p, part: 'body', style: 'Normal', heading: null, text: `פסקה חדשה ${p}` })),
  ...rows.map((row) => row.part === 'body' ? { ...row, p: row.p + count } : row),
]);

test('add stores every valid sample with its surroundings, and adding again changes nothing', () => {
  const store = setup();
  const first = addComments(store, samples.valid, texts);
  assert.equal(first.added.length, samples.valid.length);
  assert.deepEqual(first.refused, []);
  const before = readFileSync(eventsFile(store), 'utf8');
  const again = addComments(store, samples.valid, texts);
  assert.deepEqual(again.unchanged, first.added);
  assert.equal(readFileSync(eventsFile(store), 'utf8'), before);
  for (const comment of loadState(store).comments.values()) {
    assert.deepEqual(shapeProblems('comment', comment), []);
    const text = paragraphs.find((row) => row.part === comment.part && row.p === comment.p)?.text ?? '';
    assert.ok(text.includes(comment.prefix + comment.quote + comment.suffix));
    assert.ok(comment.prefix.length <= 32 && comment.suffix.length <= 32);
  }
  const second = [...loadState(store).comments.values()].find((c) => c.reviewer === 'hebrew') as StoredComment;
  assert.equal(second.occurrence, 2);
  assert.ok(second.prefix.endsWith('ואחר כך '));
});

test('add refuses each bad sample for its own reason and keeps the good ones', () => {
  const store = setup();
  const result = addComments(store, [...samples.invalid.map((bad) => bad.comment), by('grammar')], texts);
  assert.deepEqual(result.refused.map((r) => r.code), samples.invalid.map((bad) => bad.code));
  assert.equal(result.added.length, 1);
  assert.equal(addComments(store, [by('flow')], texts, 'logic').refused[0].code, 'wrong-reviewer');
  assert.equal(addComments(store, [{ ...by('flow'), reviewer: 'author', category: 'comment' }], texts).refused[0].code, 'wrong-reviewer');
  assert.equal(addComments(store, [{ ...by('grammar'), replacement: 'מסמן' }], texts).refused[0].code, 'no-change');
  assert.equal(addComments(store, [{ ...by('grammar'), kind: 'keep' }], texts).refused[0].code, 'replacement-not-allowed');
});

test('the same remark on two places, and two fixes for one place, are four comments', () => {
  const store = setup();
  const base = { ...by('hebrew'), quote: 'הגיבורה' };
  const all = [1, 2].flatMap((occurrence) => ['היא', 'האישה'].map((replacement) => ({ ...base, occurrence, replacement })));
  assert.equal(new Set(addComments(store, all, texts).added).size, 4);
});

test('a quote copied without direction marks or no-break spaces is found, and the text itself is kept', () => {
  const rows: Paragraph[] = [{ p: 0, part: 'body', style: '', heading: null, text: 'ראו\u00a0עמ\u05f3 \u200f12\u200f בספר' }];
  const checked = checkComment({ ...by('flow'), p: 0, quote: 'ראו עמ\u05f3 12' }, textsOf(rows));
  assert.ok('id' in checked);
  assert.equal(checked.quote, 'ראו\u00a0עמ\u05f3 \u200f12');
});

test('quotations are told apart from abbreviations', () => {
  const inside = (text: string): string[] => quotationSpans(text).map(([a, b]) => text.slice(a, b));
  assert.deepEqual(inside('ד"ר לוי ורמב"ם בתשפ"ד, מנכ"לית'), []);
  assert.deepEqual(inside('הוא כתב "אמר ד"ר לוי כך", וזהו'), ['אמר ד"ר לוי כך']);
  assert.deepEqual(inside('במאמר ב"הארץ שלנו" נאמר „שלום לך” וגם «כן»'), ['הארץ שלנו', 'שלום לך', 'כן']);
  assert.deepEqual(inside('הוא כתב "בלי סוף'), []);
  // the same detector as the code checks: single quotation marks count here too
  assert.deepEqual(inside("כך כתב: 'הגן סגור' ותו לא"), ['הגן סגור']);
  const whole = by('grammar');
  const around = { ...whole, quote: 'כתבה כי "השער נפתח רק פעם אחת בשנה"', replacement: 'טענה כי "השער נפתח רק פעם אחת בשנה"' };
  assert.ok('id' in checkComment(around, texts));
  assert.equal((checkComment({ ...around, replacement: 'טענה כי "השער נפתח"' }, texts) as { code: string }).code, 'inside-quotation');
});

test('the marks of a quotation are part of it, and only the typography rules may change them, both at once', () => {
  const code = (text: string, quote: string, replacement: string): string => {
    const row: Paragraph = { p: 0, part: 'body', style: '', heading: null, text };
    const checked = checkComment({ ...by('proofread'), category: 'typography', kind: 'problem', p: 0, quote, replacement, occurrence: 1 }, textsOf([row]));
    return 'code' in checked ? checked.code : 'ok';
  };
  const hebrew = 'הוא כתב "השער נפתח" ויצא.'; const latin = 'he wrote "the gate" there';
  for (const [text, quote, replacement] of [
    [hebrew, '"השער נפתח"', 'השער נפתח'], [hebrew, 'כתב "השער נפתח"', 'כתב השער נפתח'], [hebrew, '"השער נפתח"', '“השער נפתח”'], [hebrew, '"השער נפתח"', '"השער נפתח'],
    [hebrew, 'השער נפתח', '«השער נפתח»'], ['הוא כתב “השער נפתח” ויצא.', '“', ''], ['הוא כתב “השער נפתח” ויצא.', '“השער נפתח”', '"השער נסגר"'], ['הוא כתב “השער נפתח” ויצא.', '“השער נפתח”', '"השער נפתח”'],
    ["כך כתב: 'הגן סגור' ותו לא", "'הגן סגור'", '"הגן סגור"'], [latin, '"the gate"', "'the gate'"], ['הוא כתב "בלי סוף', '"בלי סוף', 'בלי סוף'],
  ] as const) assert.equal(code(text, quote, replacement), 'inside-quotation', `${quote} > ${replacement}`);
  for (const [text, quote, replacement] of [
    ['הוא כתב “השער נפתח” ויצא.', '“השער נפתח”', '"השער נפתח"'], ['הוא כתב ״השער נפתח״ ויצא.', 'כתב ״השער נפתח״', 'כתב "השער נפתח"'],
    [latin, '"the gate"', '“the gate”'], ['הוא כתב "בלי סוף', '"בלי סוף', '"בלי סוף"'], [hebrew, 'כתב "השער נפתח"', 'טען "השער נפתח"'],
  ] as const) assert.equal(code(text, quote, replacement), 'ok', `${quote} > ${replacement}`);
});

test('every quotation in a longer edit needs a copy of its own in the replacement', () => {
  const code = (text: string, replacement: string): string => {
    const row: Paragraph = { p: 0, part: 'body', style: '', heading: null, text };
    const checked = checkComment({ ...by('proofread'), category: 'typography', kind: 'problem', p: 0, quote: text, replacement, occurrence: 1 }, textsOf([row]));
    return 'code' in checked ? checked.code : 'ok';
  };
  const twice = 'כתב "השער נפתח" ושוב "השער נפתח" ויצא'; const mixed = 'כתב “השער נפתח” ושוב "השער נפתח" ויצא';
  const inner = 'he wrote “the “old gate” fell” and “old gate” there'; const unclosed = 'כתב "השער נפתח" ואז “השער "השער נפתח" בלי סוף';
  for (const [text, replacement] of [
    [twice, 'כתב "השער נפתח" ושוב "השער נסגר" ויצא'], [twice, 'כתב "השער נסגר" ושוב "השער נפתח" ויצא'], [twice, 'כתב "השער נפתח" ויצא'], [twice, 'כתב "השער נפתח" ושוב השער נפתח ויצא'],
    [mixed, 'כתב "השער נפתח" ויצא'], [mixed, 'כתב “השער נפתח” ושוב “השער נפתח” ויצא'],
    // the copy inside the longer quotation belongs to that one
    [inner, 'he wrote “the “old gate” fell” there'], [inner, 'he wrote “old gate” and “old gate” there'],
    [unclosed, 'טען ואז “השער "השער נפתח" בלי סוף'],
  ] as const) assert.equal(code(text, replacement), 'inside-quotation', `${text} > ${replacement}`);
  for (const [text, replacement] of [
    [twice, 'טען "השער נפתח" ושוב "השער נפתח" ויצא'], [twice, 'כתב "השער נפתח" "השער נפתח" "השער נפתח"'],
    [mixed, 'כתב "השער נפתח" ושוב "השער נפתח" ויצא'], [mixed, 'כתב "השער נפתח" ושוב “השער נפתח” ויצא'],
    [inner, 'she wrote “the “old gate” fell” and “old gate” there'], [inner, 'she wrote “old gate” and “the “old gate” fell” there'],
    [unclosed, 'טען "השער נפתח" ואז “השער "השער נפתח" בלי סוף'],
    // the words between two quotations can look like a third one
    ['a "-" and "b"-"c" here', 'a "b"-"c" and "-" here'],
  ] as const) assert.equal(code(text, replacement), 'ok', `${text} > ${replacement}`);
  const many = Array.from({ length: 24 }, (_, i) => i % 2 ? '“השער נפתח”' : '"השער נפתח"');
  assert.equal(code(many.join(' '), many.slice(1).join(' ')), 'inside-quotation');
});

const HELD: [text: string, held: string][] = [
  ['הוא כתב “אמר ד"ר לוי כך” ותו לא', 'אמר ד"ר לוי כך'],
  ['הוא כתב "אמר ד"ר לוי כך" ותו לא', 'אמר ד"ר לוי כך'],
  ['he wrote “foo "bar" baz” there', 'foo "bar" baz'],
  ['he wrote "foo "bar" baz" there', 'foo "bar" baz'],
  ['וכך נאמר "כדברי חז"ל".', 'כדברי חז"ל'],
  ['וכך נאמר ״לפי חז״ל והרמב״ם בתשכ״ב״ ותו לא', 'לפי חז״ל והרמב״ם בתשכ״ב'],
  ['נאמר „פסק ב"ד של מטה” ותו לא', 'פסק ב"ד של מטה'],
  ['הוא כתב "ראו ב"תולדות הגן" ובעוד" וסיים', 'ראו ב"תולדות הגן" ובעוד'],
];
test('a quotation keeps its protection over abbreviations and quotations inside it, for the store and for the code checks', () => {
  for (const [text, held] of HELD) {
    assert.deepEqual(quotationSpans(text).map(([a, b]) => text.slice(a, b)), [held], text);
    const at = text.indexOf(held);
    assert.ok(protectedSpans(text).spans.some(([a, b]) => a <= at && at + held.length <= b), text);
  }
});

test('a mark that never closes protects to the end of the paragraph', () => {
  const text = 'הוא כתב "בלי סוף ועוד מילים';
  assert.equal(protectedSpans(text).spans.some(([a, b]) => a <= text.indexOf('מילים') && b === text.length), true);
  const rows: Paragraph[] = [{ p: 0, part: 'body', style: '', heading: null, text }];
  const refused = checkComment({ ...by('grammar'), p: 0, quote: 'מילים', replacement: 'דברים' }, textsOf(rows));
  assert.equal((refused as { code: string }).code, 'inside-quotation');
  assert.equal(restsOnSource(rows[0]!), true);
});

test('a second passage in another file needs that text, and is checked against it', () => {
  const store = setup();
  const comment = { ...by('logic'), secondQuote: { file: 'ספר/פרק 1.docx', part: 'body', p: 0, quote: 'הגן סגור' } };
  assert.equal(addComments(store, [comment], texts).refused[0].code, 'no-second-text');
  const chapter: Paragraph[] = [{ p: 0, part: 'body', style: '', heading: null, text: 'כאן הגן סגור לגמרי.' }];
  const both = textsOf(paragraphs, { 'ספר\\פרק 1.docx': chapter });
  assert.equal(addComments(store, [{ ...comment, secondQuote: { ...comment.secondQuote, quote: 'הגן פתוח' } }], both).refused[0].code, 'quote-not-found');
  const [id] = addComments(store, [comment], both).added;
  const second = only(store, id).secondQuote;
  assert.equal(second?.file, 'ספר/פרק 1.docx');
  assert.equal(second?.textHash, sha(chapter[0].text));
});

test('state is the same when events are replayed or repeated, and the events are left as they were', () => {
  const store = setup();
  const { added } = addComments(store, samples.valid, texts);
  markVerdicts(store, [{ id: added[0], verdict: 'doubt', reason: 'חלש' }]);
  markApplied(store, applied(store, 1, [{ id: added[5], revisionIds: ['7', '8'] }]));
  markReviewer(store, { reviewer: 'logic', state: 'finished' });
  const { events } = readEvents(store.folder);
  const frozen = JSON.stringify(events);
  const once = computeState(events);
  assert.deepEqual(computeState(events), once);
  assert.deepEqual(computeState(events.flatMap((event) => [event, event])), once);
  assert.deepEqual(computeState([...events, ...events]), once);
  assert.equal(JSON.stringify(events), frozen);
  assert.equal(once.comments.get(added[0])?.status, 'doubted');
  assert.equal(once.comments.get(added[5])?.status, 'suggested');
});

test('a cut last line is left out, counted, and does not swallow the next event', () => {
  const store = setup();
  const first = addOne(store, by('flow'));
  appendFileSync(eventsFile(store), lines(store)[0].slice(0, 80));
  assert.equal(loadState(store).comments.size, 1);
  const second = addOne(store, by('grammar'));
  assert.deepEqual([...loadState(store).comments.keys()], [first, second]);
  assert.equal(statusOf(store).unreadableLines, 1);
});

test('respond refuses a plan that skips, repeats or invents a comment, and records nothing of it', () => {
  const store = setup();
  const { added } = addComments(store, [by('flow'), by('grammar'), samples.valid[1]], texts);
  const [flow, grammar, keep] = added;
  const reply = 'תשובה';
  const good: Outcome[] = [{ id: flow, outcome: 'answer', reply }, { id: grammar, outcome: 'suggest', reply, edits: [{ part: 'body', p: 2, quote: 'מסמן', replacement: 'מסמנת' }] }];
  const before = readFileSync(eventsFile(store), 'utf8');
  const bad: [Outcome[], RegExp][] = [
    [[good[0]], new RegExp(`${grammar}: open and not answered`)],
    [[...good, good[0]], new RegExp(`${flow}: answered twice`)],
    [[...good, { id: 'c-000000000000', outcome: 'answer', reply }], /no such comment/],
    [[...good, { id: keep, outcome: 'answer', reply }], /a keep note/],
    [[good[0], { id: grammar, outcome: 'suggest', reply }], /needs edits/],
    [[good[0], { ...good[1], edits: [{ part: 'footnote:2', p: 0, quote: 'לוי', replacement: 'כהן' }] }], /note-edit/],
    [[good[0], { ...good[1], edits: [{ part: 'body', p: 2, quote: 'השער נפתח', replacement: 'הדלת נפתחה' }] }], /inside-quotation/],
  ];
  for (const [outcomes, message] of bad) assert.throws(() => respond(store, { outcomes }, texts), message);
  assert.equal(readFileSync(eventsFile(store), 'utf8'), before);
  assert.deepEqual(respond(store, { outcomes: good }, texts).recorded, [flow, grammar]);
  assert.deepEqual([flow, grammar, keep].map((id) => only(store, id).status), ['answered', 'suggested', 'open']);
  const after = readFileSync(eventsFile(store), 'utf8');
  assert.deepEqual(respond(store, { outcomes: good }, texts), { recorded: [], unchanged: [flow, grammar] });
  assert.equal(readFileSync(eventsFile(store), 'utf8'), after);
  assert.throws(() => respond(store, { outcomes: [{ ...good[0], reply: 'אחרת' }] }, texts), /not open/);
});

test('mark --result records Word ids and the current file; a skipped suggestion is open again', () => {
  const store = setup();
  const { added } = addComments(store, [by('grammar'), by('proofread'), by('hebrew')], texts);
  const result = applied(store, 1, [{ id: added[0], wordId: '4', paraId: '0000BEEF', revisionIds: ['10', '11'] }, { id: added[1] }],
    [{ id: added[1], what: 'suggestion', reason: 'conflicting-replacements' }, { id: added[2], what: 'suggestion', reason: 'note-edit' }]);
  markApplied(store, result);
  assert.deepEqual(added.map((id) => only(store, id).status), ['suggested', 'open', 'needs-author']);
  assert.equal(only(store, added[0]).paraId, '0000BEEF');
  assert.deepEqual(shapeProblems('comment', only(store, added[0])), []);
  const known = knownForRead(loadState(store)) as { id: string; edits: { replacement: string }[] }[];
  assert.deepEqual(shapeProblems('known', known), []);
  assert.equal(known.find((k) => k.id === added[0])?.edits[0].replacement, 'מסמנת');
  const count = lines(store).length;
  markApplied(store, result);
  assert.equal(lines(store).length, count);
  assert.throws(() => markApplied(store, { ...result, sha256: sha('other') }), /changed after it was written/);
  assert.throws(() => markApplied(store, { ...result, wrote: false, out: null, error: 'the file is open in Word' }), /open in Word/);
  assert.throws(() => markApplied(store, applied(store, 2, [{ id: 'c-000000000000' }])), /not in this review/);
});

test('a file that was made from an older copy is not recorded, and nothing goes on from one', () => {
  const store = setup();
  const [id] = addComments(store, [by('grammar')], texts).added;
  const first = markFile(store, store.article).file;
  requireCurrent(store, store.article, 'review');
  const [newer, late] = [applied(store, 1, []), applied(store, 2, [{ id }])];
  markApplied(store, newer, undefined, first);
  const count = lines(store).length;
  assert.throws(() => markApplied(store, late, undefined, first), MovedOn);
  assert.throws(() => recordRevision(store, [], texts, late, undefined, { from: first }), MovedOn);
  assert.throws(() => requireCurrent(store, store.article, 'review'), /review-1\.docx, a newer file/);
  writeFileSync(join(store.project, String(newer.out)), 'typed in Word');
  assert.throws(() => requireCurrent(store, String(newer.out), 'review'), /changed after it was read/);
  assert.equal(lines(store).length, count);
});

test('status names the current file, whether it changed, the next file, the counts and who did not finish', () => {
  const store = setup();
  addComments(store, samples.valid, texts);
  assert.equal(statusOf(store).file, null);
  markApplied(store, applied(store, 1, []));
  markReviewer(store, { reviewer: 'logic', state: 'started', chapter: 'ch1' });
  markReviewer(store, { reviewer: 'logic', state: 'finished', chapter: 'ch1' });
  markReviewer(store, { reviewer: 'logic', state: 'failed', chapter: 'ch2', reason: 'no answer' });
  markReviewer(store, { reviewer: 'flow', state: 'started' });
  const status = statusOf(store);
  assert.deepEqual({ ...status.file, sha256: '' }, { path: 'הגן הנעול.review-1.docx', sha256: '', round: 1, exists: true, matches: true });
  assert.equal(status.nextFile, 'הגן הנעול.review-2.docx');
  assert.deepEqual(status.byReviewer.logic, { total: 2, open: 2 });
  assert.equal(status.byStatus.open, samples.valid.length);
  assert.equal(status.open, samples.valid.length - 1);
  assert.deepEqual(status.unfinished, [{ reviewer: 'logic', chapter: 'ch2' }, { reviewer: 'flow' }]);
  assert.equal(status.reviewers.length, 3);
  writeFileSync(join(store.project, 'הגן הנעול.review-1.docx'), 'edited by the author');
  assert.equal(statusOf(store).file?.matches, false);
});

test('a comment is found again beside its old place, and orphaned when its words are gone', () => {
  const store = setup();
  const id = addOne(store, by('grammar'));
  markFile(store, store.article, textsOf(shifted(1)));
  assert.equal(only(store, id).p, 3);
  assert.deepEqual(markFile(store, store.article, textsOf(withText(2, 'מסמן גבול', 'סוגרת עליו'))).orphaned, [id]);
  assert.equal(only(store, id).status, 'orphaned');
  assert.deepEqual(statusOf(store).orphaned.map((o) => o.id), [id]);
  assert.equal(pending(loadState(store)).length, 0);
  markFile(store, store.article, texts);
  assert.equal(only(store, id).status, 'open');
});

test('a far move is followed only when quote and both surroundings fit one place in the part', () => {
  const store = setup();
  const id = addOne(store, by('grammar'));
  const far = shifted(9);
  assert.deepEqual(markFile(store, store.article, textsOf(far)).orphaned, []);
  assert.equal(only(store, id).p, 11);
  // the same paragraph twice, both far away: no guess
  const twice = [...shifted(30), { ...paragraphs[2], p: 60 }];
  assert.deepEqual(markFile(store, store.article, textsOf(twice)).orphaned, [id]);
});

test('a far or neighbouring place with other surroundings is never taken', () => {
  const store = setup();
  const id = addOne(store, by('flow')); // "לעומת זאת" opens paragraph 5
  const lookalike = edited((rows) => rows.map((row) => row.p === 5 ? { ...row, text: 'לעומת זאת, כאן מדובר בדבר אחר לגמרי ולא בגן ההוא.' } : row));
  assert.deepEqual(markFile(store, store.article, textsOf(lookalike)).orphaned, [id]);
  const other = setup();
  const grammar = addOne(other, by('grammar'));
  // near, with one side changed, is still the same place; far, it is not
  assert.deepEqual(markFile(other, other.article, textsOf(withText(2, 'גבול. הגיבורה', 'קו ברור. הגיבורה'))).orphaned, []);
  assert.equal(only(other, grammar).status, 'open');
  const farChanged = shifted(9).map((row) => ({ ...row, text: row.text.replace('קו ברור', 'גבול').replace('החומה הגבוהה', 'הגדר').replace('גבול.', 'סוף.') }));
  assert.deepEqual(markFile(other, other.article, textsOf(farChanged)).orphaned, [grammar]);
});

test('the second passage moves with the text, and losing it orphans the comment', () => {
  const store = setup();
  const id = addOne(store, by('logic'));
  markFile(store, store.article, textsOf(shifted(7)));
  assert.deepEqual([only(store, id).p, only(store, id).secondQuote?.p], [12, 8]);
  markFile(store, store.article, texts);
  const changed = withText(1, 'ולאחר מכן', 'ואז');
  markFile(store, store.article, textsOf(changed));
  assert.equal(only(store, id).secondQuote?.textHash, sha(changed[1].text));
  assert.deepEqual(markFile(store, store.article, textsOf(withText(1, 'הוא תמיד מקום סגור', 'הוא מקום'))).orphaned, [id]);
});

test('import brings in the comments of the author once, and Word renumbering them changes nothing', () => {
  const store = setup();
  const texts2 = texts;
  const first = importRead(store, read(store, { threads: [thread({}), thread({ wordId: '2', paraId: null, body: 'נסגר', resolved: true })] }), texts2, store.article);
  assert.equal(first.added.length, 2);
  const [open, closed] = first.added.map((id) => only(store, id));
  assert.deepEqual([open.reviewer, open.status, open.author, open.quote, open.suffix.length], ['author', 'open', 'חוקרת', 'תמיד', 32]);
  assert.equal(closed.status, 'resolved');
  const count = lines(store).length;
  const again = importRead(store, read(store, { threads: [thread({ wordId: '71' }), thread({ wordId: '72', body: 'נסגר', resolved: true })] }), texts2);
  assert.deepEqual([again.added, again.changed], [[], []]);
  assert.equal(lines(store).length, count);
  assert.throws(() => importRead(store, { ...read(store, {}), sha256: sha('old') }, texts2), /read it again/);
});

test('import reads the decisions of the author: accepted, rejected, resolved, removed, answered back', () => {
  const store = setup();
  const { added } = addComments(store, [by('grammar'), by('proofread'), by('flow'), by('logic'), by('citations')], texts);
  const [yes, no, closed, gone, talk] = added;
  markApplied(store, applied(store, 1, added.map((id, i) => ({ id, wordId: String(i + 1), paraId: `0000000${i + 1}`, revisionIds: i < 2 ? [String(20 + i)] : [] }))));
  const own = (id: string, i: number, over = {}): ReadResult['threads'][number] => thread({ id, wordId: String(i), paraId: `0000000${i}`, author: 'x', body: only(store, id).body, ...over });
  const back = read(store, {
    threads: [own(yes, 1), own(no, 2), own(closed, 3, { resolved: true }), own(talk, 5, { part: 'footnote:2', p: 0, quote: '', replies: [answer('בדקתי, זה 12')] })],
    suggestions: [{ id: yes, state: 'accepted' }, { id: no, state: 'rejected' }], missing: [gone],
  });
  assert.equal(importRead(store, back, texts).replies, 1);
  assert.deepEqual(added.map((id) => only(store, id).status), ['accepted', 'rejected', 'resolved', 'resolved', 'open']);
  assert.equal(only(store, talk).replies[0].body, 'בדקתי, זה 12');
  const count = lines(store).length;
  importRead(store, back, texts);
  assert.equal(lines(store).length, count);
});

test('a solved comment that the author opens again is open; our own reply is not taken for theirs', () => {
  const store = setup();
  const [id] = importRead(store, read(store, { threads: [thread({})] }), texts, store.article).added;
  respond(store, { outcomes: [{ id, outcome: 'suggest', reply: 'הוחלף', edits: [{ part: 'body', p: 1, quote: 'תמיד', replacement: 'לרוב' }] }] }, texts);
  markApplied(store, applied(store, 1, [{ id, revisionIds: ['5'], replies: [{ wordId: '2', paraId: '00000002' }], resolved: true, author: 'Revision (Claude)' }]));
  const known = knownForRead(loadState(store)) as { author: string; revisionAuthor: string }[];
  assert.deepEqual([known[0].author, known[0].revisionAuthor], ['חוקרת', 'Revision (Claude)']);
  const mine = answer('הוחלף', { wordId: '2', paraId: null, author: 'Revision (Claude)' });
  const now = textsOf(withText(1, 'תמיד', 'לרוב'));
  const pendingRead = (over: Partial<ReadResult['threads'][number]>): ReadResult => read(store, { threads: [thread({ id, resolved: true, replies: [mine], quote: 'לרוב', ...over })], suggestions: [{ id, state: 'pending' }] });
  importRead(store, pendingRead({}), now);
  assert.equal(only(store, id).status, 'suggested');
  assert.equal(only(store, id).replies.length, 1);
  importRead(store, pendingRead({ resolved: false }), now);
  assert.equal(only(store, id).status, 'open');
  const count = lines(store).length;
  importRead(store, pendingRead({ resolved: false }), now);
  assert.equal(lines(store).length, count);
});

test('one folder for the draft, the Word file and its review copies; another for the same name elsewhere', () => {
  const { project, folder } = setup();
  const same = ['הגן הנעול.md', 'הגן הנעול.review-3.docx', join(project, 'הגן הנעול.docx'), './הגן הנעול.docx'];
  for (const name of same) assert.equal(reviewFolder(project, name), folder);
  mkdirSync(join(project, 'שני'));
  assert.notEqual(reviewFolder(project, join('שני', 'הגן הנעול.docx')), folder);
  const odd = reviewFolder(project, `${'א'.repeat(300)} <a>:"b"|?*.docx`);
  assert.match(odd.slice(odd.lastIndexOf('reviews') + 8), /^[\p{L}\p{N}_-]{1,70}$/u);
  assert.match(reviewFolder(project, 'cafe\u0301.docx'), /./);
  assert.equal(reviewFolder(project, 'cafe\u0301.docx'), reviewFolder(project, 'caf\u00e9.docx'));
  writeFileSync(join(project, 'הגן הנעול.review-7.docx'), 'x');
  assert.ok(nextReviewFile(project, 'הגן הנעול.docx', null).endsWith('הגן הנעול.review-8.docx'));
});

test('a lock left by a stopped command is taken over; one held by a running command is respected', () => {
  const store = setup();
  const lock = join(store.folder, 'events.lock');
  const hold = (owner?: object): void => { mkdirSync(lock, { recursive: true }); if (owner) writeFileSync(join(lock, 'owner'), JSON.stringify(owner)); };
  hold({ pid: spawnSync(process.execPath, ['-e', '']).pid, host: hostname(), token: 'dead' });
  addOne(store, by('flow'));
  assert.equal(existsSync(lock), false);
  hold(); // stopped before it wrote its name
  const old = new Date(Date.now() - thresholds.review.lockUnownedStaleMs - 1000);
  utimesSync(lock, old, old);
  addOne(store, by('grammar'));
  assert.ok(thresholds.review.lockUnownedStaleMs < thresholds.review.lockWaitMs);
  hold({ pid: process.ppid, host: hostname(), token: 'live' });
  const started = Date.now();
  assert.throws(() => withStoreLock(store.folder, () => assert.fail('took a lock that is in use')), /another command is writing/);
  assert.ok(Date.now() - started >= thresholds.review.lockWaitMs);
  assert.ok(existsSync(join(lock, 'owner')));
});

test('many commands at once lose nothing, through the real command line', async () => {
  const { project } = setup();
  const { build } = createRequire(join(process.cwd(), 'package.json'))('esbuild') as typeof import('esbuild');
  const aw = join(project, 'aw.mjs');
  await build({ entryPoints: [join(process.cwd(), 'src', 'main.ts')], outfile: aw, bundle: true, platform: 'node', format: 'esm', target: 'node20', loader: { '.md': 'text' }, banner: { js: "import { createRequire as __r } from 'node:module'; const require = __r(import.meta.url);" } });
  const dump = join(project, 'dump.jsonl');
  writeFileSync(dump, `\uFEFF${paragraphs.map((row) => JSON.stringify(row)).join('\r\n')}\r\n`);
  const run = (args: string[]): Promise<{ code: number | null; out: string }> => new Promise((done) => {
    const child = spawn(process.execPath, [aw, '--project-dir', project, 'comments', ...args, '--article', 'הגן הנעול.docx']);
    let out = ''; child.stdout.on('data', (data) => { out += String(data); }); child.stderr.on('data', (data) => { out += String(data); }); child.on('close', (code) => done({ code, out }));
  });
  const results = await Promise.all(samples.valid.map((comment, i) => {
    const file = join(project, `${i}.json`); writeFileSync(file, JSON.stringify([comment]));
    return run(['add', '--comments', file, '--paragraphs', dump]);
  }));
  assert.deepEqual(results.filter((r) => r.code !== 0), []);
  const status = JSON.parse((await run(['status'])).out) as { total: number; unreadableLines: number };
  assert.deepEqual([status.total, status.unreadableLines], [samples.valid.length, 0]);
  const listed = JSON.parse((await run(['list', '--open', '--reviewer', 'logic'])).out) as unknown[];
  assert.equal(listed.length, 1);
});

test('the command line returns 4 for a partly refused add and 2 for a bad call, and reading creates nothing', () => {
  const { project } = setup();
  const write = (name: string, value: unknown): string => { const path = join(project, name); writeFileSync(path, JSON.stringify(value)); return path; };
  const dump = write('p.json', paragraphs);
  const out = process.stdout.write; const err = process.stderr.write; const said: string[] = [];
  process.stdout.write = () => true; process.stderr.write = (text) => { said.push(String(text)); return true; };
  try {
    const call = (...args: string[]): number => runCommentsCli([...args, '--article', 'הגן הנעול.docx'], project);
    assert.equal(call('status'), 0);
    assert.equal(call('list'), 0);
    assert.equal(readdirSync(project).includes('.academic-helper'), false);
    assert.equal(call('add', '--comments', write('c.json', [by('flow'), samples.invalid[0].comment]), '--paragraphs', dump), 4);
    const cross = { ...by('logic'), secondQuote: { file: 'ch=1.docx', part: 'body', p: 1, quote: 'תמיד' } };
    assert.equal(call('add', '--comments', write('x.json', [cross]), '--paragraphs', dump, '--paragraphs-for', `ch=1.docx=${dump}`), 0);
    assert.equal(call('add', '--comments', write('c.json', [by('flow')])), 2);
    assert.equal(call('list', '--status', 'closed'), 2);
    assert.equal(call('mark', '--reviewer', 'nobody', '--state', 'finished'), 2);
    assert.equal(call('mark', '--reviewer', 'logic', '--state', 'finished', '--chapter', 'ch1'), 0);
    assert.equal(call('erase'), 2);
    assert.equal(runCommentsCli(['status'], project), 2);
  } finally { process.stdout.write = out; process.stderr.write = err; }
  assert.ok(said.every((line) => line.startsWith('ERROR comments: ')));
});

// ---------------------------------------------------------------- a comment in Word is never lost

const WORDS = 'הראשון השני השלישי הרביעי החמישי';
const line = (text: string, p = 0): Paragraph => ({ p, part: 'body', style: '', heading: null, text });
const note = (quote: string, over: Partial<NewComment> = {}): NewComment => ({ reviewer: 'grammar', kind: 'problem', category: 'agreement', severity: 'medium', part: 'body', p: 0, quote, body: `על ${quote}`, ...over });
/** One article whose comments are in Word; `add` gives what each reviewer said. */
function reviewed(add: NewComment[], rows = [line(WORDS), line('פסקה אחרת לגמרי', 1)]): { store: Store; ids: string[]; rows: Paragraph[] } {
  const store = setup();
  const { added, refused } = addComments(store, add, textsOf(rows));
  assert.deepEqual(refused, []);
  markApplied(store, applied(store, 1, added.map((id) => ({ id }))), textsOf(rows));
  return { store, ids: added, rows };
}
const replied = (store: Store, id: string, body: string, over: Partial<ReadResult['threads'][number]> = {}): ReadResult['threads'][number] => {
  const c = only(store, id);
  return thread({ id, wordId: c.wordId, paraId: c.paraId ?? null, author: c.author, date: c.date ?? null, body: c.wordBody ?? c.body, p: 0, quote: c.quote, replies: body ? [answer(body)] : [], ...over });
};

test('a reply under a comment whose words are gone brings it back as open, at the place where Word holds the thread', () => {
  for (const [name, now, over, place] of [
    ['the words changed and Word still holds them', 'הראשון אחר השלישי הרביעי החמישי', { quote: 'אחר' }, [0, 'אחר']],
    ['Word holds an empty place', 'הראשון השלישי הרביעי החמישי', { quote: '' }, [0, '']],
    ['the thread is there and its place is not', 'הראשון השלישי הרביעי החמישי', { quote: '', p: null }, [0, '']],
    ['the whole paragraph is gone too', '', { quote: '', p: null }, [null, '']],
  ] as const) {
    const { store, ids: [id] } = reviewed([note('השני')]);
    respond(store, { outcomes: [{ id: id!, outcome: 'ask-author', reply: 'מה הכוונה?' }] }, textsOf([line(WORDS)]));
    const after = textsOf([line(now), line('פסקה אחרת לגמרי', 1)]);
    const got = importRead(store, read(store, { threads: [replied(store, id!, 'למחוק', over)] }), after);
    assert.deepEqual(got.orphaned, [], name);
    const c = only(store, id!);
    assert.deepEqual([c.status, c.p, c.quote, c.was?.[0]?.quote], ['open', ...place, 'השני'], name);
    assert.deepEqual(shapeProblems('comment', c), [], name);
    assert.deepEqual(pending(loadState(store)).map((one) => one.id), [id], name);
    const count = lines(store).length;
    importRead(store, read(store, { threads: [replied(store, id!, 'למחוק', { ...over, body: c.body })] }), after);
    assert.equal(lines(store).length, count, `${name}: read once`);
  }
});

test('a comment in Word that lost its words before keeps its status, also in a store that recorded it as lost', () => {
  const { store, ids: [id] } = reviewed([note('השני')]);
  appendFileSync(eventsFile(store), `${JSON.stringify({ v: 1, id: 'old', ts: new Date().toISOString(), type: 'anchor', comment: id, anchor: null })}\n`);
  assert.equal(only(store, id!).status, 'open');
  assert.equal(statusOf(store).orphaned.length, 0);
});

test('a reply in a thread that is marked resolved is answered, and closed only after that', () => {
  const { store, ids: [id], rows } = reviewed([note('השני')]);
  const closed = (): ReadResult => read(store, { threads: [replied(store, id!, 'ומה עם זה?', { resolved: true })] });
  for (let n = 0; n < 2; n += 1) { importRead(store, closed(), textsOf(rows)); assert.equal(only(store, id!).status, 'open'); }
  respond(store, { outcomes: [{ id: id!, outcome: 'answer', reply: 'כך' }] }, textsOf(rows));
  importRead(store, closed(), textsOf(rows));
  assert.equal(only(store, id!).status, 'resolved');
});

test('text deleted with its thread leaves an unanswered reply open; deleting only the thread closes it', () => {
  for (const [now, status] of [['הראשון השלישי הרביעי החמישי', 'open'], [WORDS, 'resolved']] as const) {
    const { store, ids: [id, quiet], rows } = reviewed([note('השני'), note('השלישי')]);
    const own = importRead(store, read(store, { threads: [replied(store, id!, 'למחוק'), replied(store, quiet!, ''), thread({ wordId: '40', paraId: '000000F0', p: 0, quote: 'השני' })] }), textsOf(rows)).added[0]!;
    importRead(store, read(store, { missing: [id!, quiet!, own] }), textsOf([line(now), rows[1]!]));
    assert.deepEqual([id!, own, quiet!].map((one) => only(store, one).status), [status, status, 'resolved']);
    if (status !== 'open') continue;
    respond(store, { outcomes: [id!, own].map((one) => ({ id: one, outcome: 'answer', reply: 'נמחק' })) }, textsOf([line(now)]));
    importRead(store, read(store, { missing: [id!, quiet!, own] }), textsOf([line(now)]));
    assert.deepEqual([id!, own].map((one) => only(store, one).status), ['resolved', 'resolved']);
  }
});

test('our own suggestion takes the comments on its words along, and rejecting it brings them back', () => {
  const store = setup(); const rows = [line(WORDS)];
  const own = importRead(store, read(store, { threads: [thread({ p: 0, quote: 'השני השלישי', wordId: '30', paraId: '000000F1' })] }), textsOf(rows), store.article).added[0]!;
  const { added } = addComments(store, [
    note('השני', { replacement: 'השניה' }), note('השני השלישי', { body: 'חלק מן המילים' }), note('הראשון השני', { body: 'ספק' }), note('השלישי', { body: 'ליד' }),
    note('הרביעי', { replacement: '' }), note('הרביעי', { body: 'נמחק' }),
  ], textsOf(rows));
  const [edit, open, doubted, beside, cut, gone] = added as [string, string, string, string, string, string];
  markVerdicts(store, [{ id: doubted, verdict: 'doubt', reason: 'חלש' }]);
  const now = [line('הראשון השניה השלישי  החמישי')];
  const result = applied(store, 1, [{ id: edit, revisionIds: ['1', '2'] }, { id: cut, revisionIds: ['3'] }]);
  assert.deepEqual(markApplied(store, result, textsOf(now), undefined, textsOf(rows)).orphaned, []);
  const seen = (): unknown[] => [open, doubted, beside, gone, own].map((id) => { const c = only(store, id); return [c.status, c.quote]; });
  assert.deepEqual(seen(), [['open', 'השניה השלישי'], ['doubted', 'הראשון השניה'], ['open', 'השלישי'], ['open', ''], ['open', 'השניה השלישי']]);
  for (const id of added) assert.deepEqual(shapeProblems('comment', only(store, id)), []);
  // Word can hold less of the new words than the store knows
  const mine = thread({ id: own, p: 0, quote: ' השלישי', wordId: '30', paraId: '000000F1' });
  importRead(store, read(store, { threads: [mine], suggestions: [edit, cut].map((id) => ({ id, state: 'pending' as const })) }), textsOf(now));
  assert.equal(only(store, own).quote, 'השניה השלישי');
  importRead(store, read(store, { threads: [{ ...mine, quote: 'השני השלישי' }], suggestions: [edit, cut].map((id) => ({ id, state: 'rejected' as const })) }), textsOf(rows));
  assert.deepEqual(seen(), [['open', 'השני השלישי'], ['doubted', 'הראשון השני'], ['open', 'השלישי'], ['open', 'הרביעי'], ['open', 'השני השלישי']]);
});

test('a second passage goes along with our own suggestion too', () => {
  const store = setup(); const rows = [line(WORDS), line('ועוד פסקה כאן', 1)];
  const { added } = addComments(store, [note('הרביעי', { replacement: 'השביעי' }), { ...by('logic'), p: 1, quote: 'ועוד פסקה', secondQuote: { part: 'body', p: 0, quote: 'השלישי הרביעי' } }], textsOf(rows));
  const now = [line(WORDS.replace('הרביעי', 'השביעי')), rows[1]!];
  markApplied(store, applied(store, 1, [{ id: added[0], revisionIds: ['1'] }]), textsOf(now), undefined, textsOf(rows));
  assert.deepEqual([only(store, added[1]!).status, only(store, added[1]!).secondQuote?.quote], ['open', 'השלישי השביעי']);
  markFile(store, store.article, textsOf(rows));
  assert.equal(only(store, added[1]!).secondQuote?.quote, 'השלישי הרביעי');
});
