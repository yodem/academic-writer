import { test } from 'node:test';
import assert from 'node:assert/strict';
import { applyPlan, classify, __setDataDir, __confirm } from '../src/revise.js';
import { checkPlan, computeState, restsOnSource, textsOf, toAudit, type Paragraph, type ReviewEvent, type StoredComment } from '../src/comments.js';
import { __setTransport } from '../src/gemini.js';
import { setPathArguments } from '../src/paths.js';
import { mkdtempSync, readFileSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
test('plugin_defect goes to the ledger; voice_signal needs confirmation', async () => {
  const d = mkdtempSync(join(tmpdir(), 'aw-')); mkdirSync(join(d, 'voice')); writeFileSync(join(d, 'voice/pairs.jsonl'), '');
  __setDataDir(d); __confirm(async () => false);
  await applyPlan({ runId: 't', pluginVersion: '0.13.0', items: [
    { id: 'a', category: 'plugin_defect', proposal: { step: 'evidence.extract', authorWords: 'used the Ibn Tibbon translation, not Makbili' } },
    { id: 'b', category: 'voice_signal', proposal: { before: 'יתרה מזאת', after: 'זאת ועוד' } } ] });
  assert.match(readFileSync(join(d, 'feedback/ledger.jsonl'), 'utf8'), /Makbili/);
  assert.equal(readFileSync(join(d, 'voice/pairs.jsonl'), 'utf8'), '');
});

function project(): string {
  const root = mkdtempSync(join(tmpdir(), 'aw-revise-')); mkdirSync(join(root, '.academic-helper'));
  const data = join(root, 'data'); mkdirSync(data);
  setPathArguments(['--data-dir', data, '--project-dir', root]); __setDataDir(data); __confirm(async () => false);
  return root;
}
test('a text edit is reported only when it was made, and its new words are never read as a pattern', async () => {
  const root = project();
  writeFileSync(join(root, 'a.md'), 'The price was high. Twice, twice.', 'utf8');
  const result = await applyPlan({ runId: 'r1', pluginVersion: '1', items: [
    { id: 'made', category: 'text_edit', proposal: { file: 'a.md', before: 'high', after: "$& and $' and $1" } },
    { id: 'no-file', category: 'text_edit', proposal: { before: 'price', after: 'cost' } },
    { id: 'twice', category: 'text_edit', proposal: { file: 'a.md', before: 'wice', after: 'x' } },
    { id: 'outside', category: 'text_edit', proposal: { file: '../a.md', before: 'price', after: 'cost' } } ] });
  assert.equal(readFileSync(join(root, 'a.md'), 'utf8'), "The price was $& and $' and $1. Twice, twice.");
  assert.deepEqual(result.applied, ['made']);
  assert.deepEqual(result.deferred, ['no-file', 'twice', 'outside']);
  assert.deepEqual(result.notMade.map((item) => item.id), ['no-file', 'twice', 'outside']);
});
test('a voice signal the author said yes to is written, and the plugin feedback keeps who wrote it', async () => {
  const root = project();
  const result = await applyPlan({ runId: 'r2', pluginVersion: '1', items: [
    { id: 'yes', category: 'voice_signal', confirmed: true, proposal: { before: 'A.', after: 'B.' } },
    { id: 'words', category: 'voice_signal', confirmed: true, proposal: { styleWords: { avoid: ['x'] } } },
    { id: 'no', category: 'voice_signal', proposal: { before: 'C.', after: 'D.' } },
    { id: 'bug', category: 'plugin_defect', author: 'Dana', proposal: { authorWords: 'too many comments' } } ] });
  assert.deepEqual([result.applied, result.deferred], [['yes', 'words', 'bug'], ['no']]);
  assert.deepEqual(readFileSync(join(root, 'data', 'voice', 'pairs.jsonl'), 'utf8').trim().split('\n').map((line) => (JSON.parse(line) as { before: string }).before), ['A.']);
  assert.equal((JSON.parse(readFileSync(join(root, 'data', 'feedback', 'ledger.jsonl'), 'utf8')) as { author: string }).author, 'Dana');
});
test("classify takes the reader's {items, summary}, and who wrote each comment comes from the file", async () => {
  project(); process.env.GOOGLE_API_KEY = 'test-key';
  __setTransport(async () => ({ text: JSON.stringify({ items: [{ id: 'comment-1', category: 'argument', proposal: {}, author: 'someone else' }, { id: 'comment-2', category: 'argument', proposal: {} }] }), finishReason: 'STOP', usage: { in: 1, out: 1 } }));
  const items = [{ id: 'comment-1', kind: 'comment', text: 'why?', author: 'Dana' }, { id: 'comment-2', kind: 'comment', text: 'how?', author: 'Logic (Claude)' }];
  const got = await classify({ items, summary: { byKind: { comment: 2 } } }, 'r3');
  assert.deepEqual(got.items.map((item) => item.author), ['Dana', 'Logic (Claude)']);
  assert.deepEqual((await classify(items, 'r4')).items.length, 2);
  await assert.rejects(classify({ summary: {} }, 'r5'), /list of items/u);
});

test("the responder's plan: one outcome each, exact quotes, no overlap, no rejected change again", () => {
  const rows: Paragraph[] = [{ p: 0, part: 'body', style: '', heading: null, text: 'הבית הגדול עמד ליד הנהר הרחב, והבית הקטן נעלם.' }, { p: 5, part: 'body', style: '', heading: null, text: 'שוב נזכר הבית הגדול, ואחריו הנהר.' }, { p: 0, part: 'footnote:1', style: '', heading: null, text: 'ראו שם.' }];
  const texts = textsOf(rows);
  const id = (n: number): string => `c-00000000000${n}`;
  const comment = (n: number, reviewer: string): StoredComment => ({ id: id(n), reviewer, kind: 'problem', category: 'comment', severity: 'medium', part: 'body', p: 0, quote: 'הבית', prefix: '', suffix: '', occurrence: 1, textHash: '', body: 'x', parent: null, status: 'open', rounds: 0, replies: [] } as StoredComment);
  const event = (n: number, body: object): ReviewEvent => ({ v: 1, id: `e${n}`, ts: '2027-01-01T00:00:00.000Z', ...body } as ReviewEvent);
  const state = computeState([...[1, 2, 3, 4, 5, 6, 7].map((n) => event(n, { type: 'added', comment: comment(n, n === 2 ? 'author' : 'hebrew') })),
    event(20, { type: 'rejected', comment: id(1), edits: [{ part: 'body', p: 0, quote: 'הנהר\u00a0הרחב', replacement: 'הנהר' }] })]);
  const plan = (n: number, ...edits: [number, string, string][]): object => ({ id: id(n), outcome: 'suggest', reply: 'כך', touchesCitation: false, edits: edits.map(([p, quote, replacement]) => ({ part: 'body', p, quote, replacement })) });
  const check = (...outcomes: object[]): Record<string, string> => {
    const asked = [...new Set(outcomes.map((o) => (o as { id: string }).id))];
    const { good, bad } = checkPlan(state, { outcomes }, asked, texts);
    return Object.fromEntries([...good.map((o) => [o.id.slice(-1), 'ok']), ...bad.map((b) => [b.id.slice(-1), b.code])]);
  };
  // the author's own comment keeps its edit, whatever the order
  assert.deepEqual(check(plan(1, [0, 'הבית הגדול', 'הבית']), plan(2, [0, 'הגדול עמד', 'עמד'])), { 1: 'overlap', 2: 'ok' });
  // the same edit under two comments is one change
  assert.deepEqual(check(plan(1, [0, 'הבית הגדול', 'הבית']), plan(3, [0, 'הבית הגדול', 'הבית'])), { 1: 'ok', 3: 'ok' });
  assert.deepEqual(check(plan(1, [0, 'הבית הגדול', 'הבית'], [0, 'הגדול', 'הישן'])), { 1: 'overlap' });
  // rejected before: with other spaces, and with more words quoted around it
  assert.deepEqual(check(plan(3, [0, 'הנהר הרחב', 'הנהר'])), { 3: 'rejected-before' });
  assert.deepEqual(check(plan(3, [0, 'ליד הנהר הרחב,', 'ליד הנהר,'])), { 3: 'rejected-before' });
  assert.deepEqual(check(plan(3, [0, 'הנהר הרחב', 'הנחל'])), { 3: 'ok' });
  assert.deepEqual(check(plan(1, [0, 'הבית העתיק', 'הבית']), { ...plan(3, [0, 'הגדול', 'הישן']), touchesCitation: undefined }, { id: id(4), outcome: 'answer', reply: '' },
    { id: id(5), outcome: 'answer', reply: 'א' }, { id: id(5), outcome: 'answer', reply: 'ב' }, { ...plan(6), edits: [{ part: 'footnote:1', p: 0, quote: 'שם', replacement: 'כאן' }] }),
  { 1: 'quote-not-found', 3: 'bad-shape', 4: 'bad-shape', 5: 'twice', 6: 'note-edit' });
  assert.deepEqual(checkPlan(state, undefined, [id(1)], texts).bad.map((b) => b.code), ['no-answer']);
  // a rejected change stays rejected after the text around it changed
  const moved = textsOf([{ ...rows[1], text: 'במקום אחר לגמרי זורם הנהר הרחב.' }]);
  assert.deepEqual(checkPlan(state, { outcomes: [plan(4, [5, 'הנהר הרחב', 'הנהר'])] }, [id(4)], moved).bad.map((b) => b.code), ['rejected-before']);
});

test('code decides what is checked against the sources, and the flag of the model can only add to it', () => {
  const row = (text: string, over: Partial<Paragraph> = {}): Paragraph => ({ p: 0, part: 'body', style: '', heading: null, text, ...over });
  for (const cited of [row('הבית נבנה.', { notes: ['footnote:1'] }), row('הבית נבנה (לוי, תולדות, עמ\' 4).'), row('כך נאמר (בראשית א, ג) במפורש.'), row('כך גם אצל לוי [שם].'), row('The house was built (Levy 1990).'), row('הוא כתב "הבית נבנה אז" ותו לא.'), row('ובאו כולם', { style: 'Quote' })]) assert.ok(restsOnSource(cited), cited.text);
  for (const free of [row('הבית נבנה (כך נראה) בחיפזון.'), row('הבית של ד"ר לוי נבנה.')]) assert.ok(!restsOnSource(free), free.text);
  type Given = Parameters<typeof toAudit>[0][number];
  const outcome = (n: number, quote: string, replacement: string, touchesCitation = false): Given => ({ id: `c-00000000000${n}`, outcome: 'suggest', reply: 'x', touchesCitation, edits: [{ part: 'body', p: 0, quote, replacement }] });
  const audited = (text: Paragraph, ...outcomes: Given[]): string[] => toAudit(outcomes, textsOf([text])).map((item) => `${item.row.text} ${item.ids.map((id) => id.slice(-1)).join('')}`);
  const plain = row('הבית נבנה בחיפזון.');
  assert.deepEqual(audited(plain, outcome(1, 'נבנה', 'הוקם')), []);
  assert.deepEqual(audited(plain, outcome(1, 'נבנה', 'הוקם', true)), ['הבית הוקם בחיפזון. 1']);
  assert.deepEqual(audited(plain, outcome(1, 'נבנה', 'הוקם (לוי 1990)')), ['הבית הוקם (לוי 1990) בחיפזון. 1']); // the change itself brings a citation
  const noted = row('הבית נבנה בחיפזון.', { notes: ['footnote:1'] });
  // suggestions of one paragraph are read together, and the same edit under two comments is one change
  assert.deepEqual(audited(noted, outcome(1, 'נבנה', 'הוקם'), outcome(2, 'בחיפזון', 'לאט'), outcome(3, 'נבנה', 'הוקם')), ['הבית הוקם לאט. 123']);
  // together they make a quotation that neither makes alone
  assert.deepEqual(audited(plain, outcome(1, 'נבנה', '"נבנה'), outcome(2, 'בחיפזון.', 'בחיפזון".')), ['הבית "נבנה בחיפזון". 12']);
});
