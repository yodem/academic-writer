// `aw book` end to end on an invented Hebrew book of three chapters, as one Word file and as a folder of files. Canned
// answers stand in for the agents, and the real Word engine reads and writes the files.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { bookAt, chaptersIn, look, onlyOurs, type BookAt } from '../src/book-chapters.ts';
import { checkerStep, collectStep, confirmBook, geminiChapter, nextStep, prepareBook, runBookCli } from '../src/book.ts';
import { loadState, openStore, type StoredComment } from '../src/comments.ts';
import { __setTransport } from '../src/gemini.ts';
import { AwError } from '../src/ledger.ts';
import { setPathArguments } from '../src/paths.ts';
import { dumpArticle, inReview } from '../src/review-run.ts';
import { prepareRevision, checkAnswer, auditAnswer, buildRevision } from '../src/revise.ts';
import type { Paragraph } from '../src/review.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };

const repo = join(import.meta.dirname, '..', '..', '..', '..', '..'); // from dist-test/cli/tests
process.env.CLAUDE_PLUGIN_ROOT = join(repo, 'src');
process.env.GOOGLE_API_KEY = 'test-key';
delete process.env.AW_MAX_USD;
const skip = spawnSync('pandoc', ['--version']).status !== 0 ? 'pandoc is not installed' : false;

const ONE = '# השער הנעול\n\nבפרק הבא נראה מי נעל את השער. השער נבנה בשנת 1870 בידי בני העיר.[^1]\n\nהשער הוא סמל של גבול.\n\n[^1]: פנקס העיר, עמ\' 3.\n';
const TWO = '# המפתח האבוד\n\nהמפתח נמצא בחצר, ואיש לא ידע של מי הוא.\n\nהמפתח הוא סמל של כוח.\n';
const THREE = '# העיר והשער\n\nהשער נבנה בשנת 1890, לאחר השרפה. מכאן שהעיר איחרה להיבנות.\n\nלסיכום, השער הוא מקום מפגש ולא גבול.\n';
const CHAPTERS = [ONE, TWO, THREE];
const TITLES = ['השער הנעול', 'המפתח האבוד', 'העיר והשער'];

type Agent = { reviewer?: string; agent: string; prompt: string; answer: string };
type Step = { step: string; agents?: Agent[]; gemini?: string[]; chapter?: { n: number; title: string }; message?: string; chaptersLeft?: number; ifYouStop?: string };
type Listed = { confirmed: boolean; moved?: boolean; round: string | null; why: string; opening?: string; chapters: { id: string; n: number; title: string; words: number; word: string; isNew?: boolean; leftOut?: boolean }[]; estimate: { chapters: number; agentsPerChapter: { agents: number }[]; notes: number; comparison: number; totalAgents: number; message: string } };
type Book = { at: BookAt; root: string; given: string };

function book(kind: 'file' | 'folder', parts = CHAPTERS): Book {
  const base = mkdtempSync(join(tmpdir(), 'aw-book-')); const root = join(base, 'proj');
  mkdirSync(join(root, '.academic-helper'), { recursive: true });
  writeFileSync(join(root, '.academic-helper', 'profile.md'), '---\ntargetLanguage: Hebrew\n---\n');
  setPathArguments(['--data-dir', join(base, 'data'), '--project-dir', root]);
  if (kind === 'file') writeFileSync(join(root, 'book.md'), parts.join('\n').replace(/^/u, '% ספר\n\n'), 'utf8');
  // natural order: 2 comes before 10
  else { mkdirSync(join(root, 'book')); parts.forEach((text, i) => writeFileSync(join(root, 'book', `${[1, 2, 10][i]}-פרק.md`), text, 'utf8')); }
  const given = kind === 'file' ? 'book.md' : 'book';
  return { at: bookAt(root, given), root, given };
}
const list = (b: Book, round?: 'substance' | 'language'): Listed => prepareBook(b.at, { geminiOnly: false, ...(round ? { round } : {}) }) as Listed;
const start = (b: Book, round?: 'substance' | 'language', geminiOnly = false): { started: boolean } => confirmBook(b.at, { geminiOnly, ...(round ? { round } : {}) }) as { started: boolean };
const next = (b: Book): Step => nextStep(b.at, b.given) as Step;
const fence = (value: unknown): string => `\`\`\`json\n${JSON.stringify(value)}\n\`\`\``;
function save(path: string, value: unknown): void { mkdirSync(dirname(path), { recursive: true }); writeFileSync(path, fence(value), 'utf8'); }
const rowsIn = (path: string): Paragraph[] => readFileSync(path, 'utf8').split('\n').filter(Boolean).map((line) => JSON.parse(line) as Paragraph);
const place = (rows: Paragraph[], quote: string): { part: string; p: number; quote: string } => { const row = rows.find((one) => one.text.includes(quote))!; return { part: row.part, p: row.p, quote }; };
const xml = (docx: string, part = 'word/comments.xml'): string => spawnSync('python3', ['-I', '-c', 'import sys,zipfile; sys.stdout.buffer.write(zipfile.ZipFile(sys.argv[1]).read(sys.argv[2]))', docx, part], { encoding: 'utf8' }).stdout;

const scores = ['structure', 'argument_logic', 'citation_completeness', 'source_coverage', 'writing_quality', 'academic_conventions'].map((id) => ({ id, score: 7, finding: 'בסדר' }));
function answerReviewers(step: Step, extra: (agent: Agent, rows: Paragraph[]) => unknown = () => undefined): void {
  for (const agent of step.agents!) {
    const file = /(?:The article|The section to review|Article, one JSON object per line): (.+)/u.exec(agent.prompt)![1]!;
    save(agent.answer, extra(agent, rowsIn(file)) ?? (agent.reviewer === 'scorecard' ? { scores, findings: [] } : []));
  }
}
const notesOf = (rows: Paragraph[]): object => {
  const at = place(rows, rows.find((row) => row.part === 'body' && row.heading === null)!.text);
  return { thesis: [{ text: 'טענת הפרק', ...at }], claims: [{ text: 'טענה', strength: 'certain', ...at }], terms: [], facts: [], promises: [], stories: [], questions: [] };
};
function answerNotes(step: Step): void { for (const agent of step.agents!) save(agent.answer, notesOf(rowsIn(/The chapter: (.+)/u.exec(agent.prompt)![1]!))); }
type Told = { chapters: { chapter: string; title: string; text: string; notes: Record<string, { p: number; quote: string }[]> }[]; madeBefore: { body: string }[] };
const told = (step: Step): Told => JSON.parse(readFileSync(/: (.+)$/u.exec(step.agents![0]!.prompt)![1]!, 'utf8')) as Told;
const summary = { thesis: 'השער הוא גבול ומפגש כאחד.', promises: [], balance: 'הפרק השני קצר.', decisions: ['לקבוע את שנת הבנייה.'] };
/** A remark in the last chapter about the first: the year the gate was built. */
function yearRemark(step: Step, change: object = {}): object {
  const { chapters } = told(step); const of = (title: string): Told['chapters'][number] => chapters.find((one) => one.title === title)!;
  const [first, last] = [of(TITLES[0]!), of(TITLES[2]!)];
  return { reviewer: 'logic', kind: 'problem', category: 'fact-mismatch', severity: 'high', chapter: last.chapter, ...place(rowsIn(last.text), 'נבנה בשנת 1890'), body: `כאן כתוב 1890, ובפרק "${TITLES[0]}" כתוב "נבנה בשנת 1870". איזו שנה נכונה?`, secondQuote: { chapter: first.chapter, ...place(rowsIn(first.text), 'נבנה בשנת 1870') }, ...change };
}
function judge(b: Book): void {
  const plan = checkerStep(b.at, {}) as { needed: boolean; prompt: string; answer: string };
  if (!plan.needed) return;
  const asked = JSON.parse(readFileSync(/The comments: (.+)/u.exec(plan.prompt)![1]!, 'utf8')) as { id: string; part: string; p: number; quote: string; secondQuote?: { part: string; p: number; quote: string } }[];
  const rows = rowsIn(/The article: (.+)/u.exec(plan.prompt)![1]!);
  // the second reader finds both places of every comment in the one file it is given
  for (const c of asked) for (const spot of [c, ...(c.secondQuote ? [c.secondQuote] : [])]) assert.ok(rows.find((row) => row.part === spot.part && row.p === spot.p)?.text.includes(spot.quote), spot.quote);
  save(plan.answer, { verdicts: asked.map((c) => ({ id: c.id, verdict: 'keep', reason: 'נבדק' })) });
  checkerStep(b.at, { apply: true });
}
/** Goes on until the round is done and says which steps there were. */
function finish(b: Book, options: { reviewer?: (agent: Agent, rows: Paragraph[]) => unknown; comparison?: (step: Step) => unknown[] } = {}): { steps: string[]; message: string } {
  const steps: string[] = [];
  for (let i = 0; i < 40; i += 1) {
    const step = next(b);
    steps.push(step.chapter ? `chapter ${step.chapter.title}` : step.step);
    if (step.step === 'done' || step.step === 'stopped') return { steps, message: step.message! };
    if (step.step === 'chapter') answerReviewers(step, options.reviewer);
    else if (step.step === 'notes') answerNotes(step);
    else if (step.step === 'compare') save(step.agents![0]!.answer, { summary, comments: options.comparison?.(step) ?? [] });
    if (step.step !== 'check') collectStep(b.at, {});
    judge(b);
  }
  throw new Error(`the round does not end: ${steps.join(', ')}`);
}
const commentsOf = (b: Book, name = b.given): StoredComment[] => [...loadState(openStore(b.root, join(b.root, name))).comments.values()];
const copies = (folder: string): string[] => readdirSync(folder).filter((name) => /\.review-\d+\.docx$/u.test(name)).sort();
/** What an author does in Word: moves the first chapter to the end, or changes words. The comments in the file stay on their words. */
function inWord(path: string, script: string, ...args: string[]): void {
  const done = spawnSync('python3', ['-I', '-c', `
import re, sys, zipfile
path = sys.argv[1]
with zipfile.ZipFile(path) as z: parts = [(i, z.read(i)) for i in z.infolist()]
def change(x):
${script.split('\n').map((line) => `    ${line}`).join('\n')}
    return x
with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
    for i, data in parts: z.writestr(i.filename, change(data.decode('utf-8')).encode('utf-8') if i.filename == 'word/document.xml' else data)
`, path, ...args], { encoding: 'utf8' });
  assert.equal(done.status, 0, done.stderr);
}
const FIRST_TO_END = `heads = [m.start() for m in re.finditer(r'<w:p>(?:(?!</w:p>).)*?w:val="Heading1"', x, re.S)]
end = x.index('<w:sectPr') if '<w:sectPr' in x else x.index('</w:body>')
assert len(heads) == 3
x = x[:heads[0]] + x[heads[1]:end] + x[heads[0]:heads[1]] + x[end:]`;
const REPLACE = `assert sys.argv[2] in x
x = x.replace(sys.argv[2], sys.argv[3])`;

for (const kind of ['file', 'folder'] as const) test(`${kind}: the list, the estimate, one round to Word with a remark on two chapters, and nothing left`, { skip }, () => {
  const b = book(kind);
  const listed = list(b);
  assert.equal(listed.confirmed, false);
  assert.deepEqual(listed.chapters.map((chapter) => chapter.title), TITLES);
  assert.deepEqual(listed.chapters.map((chapter) => chapter.n), [1, 2, 3]);
  assert.ok(listed.chapters.every((chapter) => chapter.words > 5 && chapter.word.endsWith('.docx')));
  // logic, flow, scorecard and the second reader for each; three note takers and two for the comparison
  assert.deepEqual(listed.estimate.agentsPerChapter.map((row) => row.agents), [4, 4, 4]);
  assert.equal(listed.estimate.totalAgents, 17);
  assert.throws(() => next(b), /book confirm/u, 'nothing starts before the author said yes');
  start(b);

  const refusedFirst: object[] = [];
  const { steps, message } = finish(b, {
    reviewer: (agent, rows) => agent.reviewer === 'logic' && rows[0]!.text === TITLES[1] ? [{ reviewer: 'logic', kind: 'problem', category: 'undefined-term', severity: 'medium', ...place(rows, 'סמל של כוח'), body: 'של מי הכוח?' }] : undefined,
    comparison: (step) => {
      const good = yearRemark(step) as { chapter: string; secondQuote: { chapter: string } };
      assert.ok(!step.agents![0]!.prompt.includes('השער'), 'paths only');
      refusedFirst.push(good);
      return [good, { ...good, chapter: good.secondQuote.chapter, secondQuote: { ...good.secondQuote, chapter: good.chapter } }];
    },
  });
  assert.deepEqual(steps, [...TITLES.map((title) => `chapter ${title}`), 'notes', 'compare', 'done']);

  const where = kind === 'file' ? b.root : join(b.root, 'book');
  const lastFile = kind === 'file' ? 'book.md' : 'book/10-פרק.md';
  // one file for the whole book; in a folder only the chapters that got comments
  assert.deepEqual(copies(where), kind === 'file' ? ['book.review-1.docx'] : ['10-פרק.review-1.docx', '2-פרק.review-1.docx']);
  const remark = commentsOf(b, lastFile).find((c) => c.category === 'fact-mismatch')!;
  assert.equal(remark.reviewer, 'logic');
  assert.equal(remark.secondQuote!.file, kind === 'file' ? undefined : 'book/1-פרק.docx');
  const inFile = xml(join(where, kind === 'file' ? 'book.review-1.docx' : '10-פרק.review-1.docx'));
  assert.match(inFile, /איזו שנה נכונה/u);
  assert.match(inFile, /להשוות עם[^<]*נבנה בשנת 1870/u);
  assert.match(xml(join(where, kind === 'file' ? 'book.review-1.docx' : '10-פרק.review-1.docx'), 'word/document.xml'), /commentRangeStart/u);
  const page = readFileSync(join(b.at.folder, 'book-summary.md'), 'utf8');
  assert.match(page, /השער הוא גבול ומפגש כאחד/u);
  assert.match(page, /לקבוע את שנת הבנייה/u);
  assert.match(page, /הערות שלא היה אפשר להניח/u); // the remark that sat in the earlier chapter
  assert.match(message, /book-summary\.md/u);
  assert.match(message, /42\/60/u);

  // the round is finished: nothing is due but the author's answers
  const after = list(b);
  assert.equal(after.confirmed, true);
  assert.equal(after.round, null);
  assert.match(after.why, /write revise/u);
  // no title, quote or remark in the activity record
  const runs = join(b.root, '.academic-helper', 'runs');
  const record = readdirSync(runs).map((run) => readFileSync(join(runs, run, 'activity.jsonl'), 'utf8')).join('');
  assert.match(record, /"flow":"book".*"step":"compare"/u);
  assert.equal(record.match(/run_end/gu)!.length, 1);
  assert.ok(!/[א-ת]/u.test(record));
});

test('a book without chapter headings is refused with what to do, and the opening pages are not taken for a chapter', { skip }, () => {
  const plain = book('file', ['פסקה אחת בלי כותרת.\n', 'ועוד אחת.\n']);
  assert.throws(() => list(plain), /no headings[\s\S]*Heading 1[\s\S]*folder/u);
  const single = book('file', ['# כותרת הספר\n\nפתיחה.\n\n## פרק ראשון\n\nטקסט.\n\n## פרק שני\n\nטקסט אחר.\n']);
  const listed = list(single);
  assert.deepEqual(listed.chapters.map((chapter) => chapter.title), ['פרק ראשון', 'פרק שני']);
  assert.match(listed.opening!, /words before the first chapter are not read/u);
  const long = book('file', [`${'מילה '.repeat(thresholds.review.bookOpeningWords)}\n`, ...CHAPTERS]);
  assert.equal(list(long).chapters.length, 4);
});

test('a run that stops goes on with the agents that did not answer, and finished chapters are not read again', { skip }, () => {
  const b = book('file'); list(b); start(b, 'substance');
  const first = next(b);
  answerReviewers(first); collectStep(b.at, {}); judge(b);
  const second = next(b);
  assert.equal(second.chapter!.title, TITLES[1]);
  assert.match(second.ifYouStop!, /--book "book\.md"/u);
  // one of three answered, and then the usage limit was reached
  const logic = second.agents!.find((agent) => agent.reviewer === 'logic')!;
  save(logic.answer, []);
  // another day: the same list, and a yes
  assert.equal(list(b).estimate.chapters, 2);
  start(b);
  const resumed = next(b);
  assert.equal(resumed.chapter!.title, TITLES[1]);
  assert.deepEqual(resumed.agents!.map((agent) => agent.reviewer), ['flow', 'scorecard']);
  answerReviewers(resumed); collectStep(b.at, {}); judge(b);
  assert.deepEqual(finish(b).steps, [`chapter ${TITLES[2]}`, 'notes', 'compare', 'done']);
  assert.deepEqual(copies(b.root), [], 'no comments, so no copy');
});

test('an agent that failed is asked again in the next run, and only that one', { skip }, () => {
  const b = book('folder'); list(b); start(b);
  const step = next(b);
  answerReviewers(step); writeFileSync(step.agents!.find((agent) => agent.reviewer === 'flow')!.answer, 'I could not read the file.', 'utf8');
  assert.deepEqual((collectStep(b.at, {}) as { failed: string[] }).failed, ['flow']);
  const { message } = finish(b);
  assert.match(message, /Flow/u);
  assert.match(message, /1 chapter\(s\)/u);
  assert.match(message, /Hebrew and Flow reviewers are listed in the report only/u);
  start(b);
  const again = next(b);
  assert.equal(again.chapter!.title, TITLES[0]);
  assert.deepEqual(again.agents!.map((agent) => agent.reviewer), ['flow']);
});

for (const kind of ['file', 'folder'] as const) test(`${kind}: only the chapter the author changed is read again, and its notes with it`, { skip }, () => {
  const b = book(kind); list(b); start(b); finish(b);
  inWord(join(b.root, kind === 'file' ? 'book.docx' : 'book/2-פרק.docx'), REPLACE, 'נמצא בחצר', 'נמצא בגינה');
  const listed = list(b);
  assert.equal(listed.round, 'substance');
  assert.deepEqual([listed.estimate.chapters, listed.estimate.notes, listed.estimate.comparison], [1, 1, 2]);
  start(b);
  assert.deepEqual(finish(b).steps, [`chapter ${TITLES[1]}`, 'notes', 'compare', 'done']);
});

test('a moved chapter keeps its comments and notes, and only the comparison runs again', { skip }, () => {
  const b = book('file'); list(b); start(b);
  finish(b, { comparison: (step) => [yearRemark(step)] });
  const before = list(b).chapters.map((chapter) => chapter.id);
  inWord(join(b.root, 'book.review-1.docx'), FIRST_TO_END);
  const listed = list(b);
  assert.equal(listed.moved, true);
  assert.deepEqual(listed.chapters.map((chapter) => chapter.id), [before[1], before[2], before[0]]);
  assert.deepEqual([listed.round, listed.estimate.chapters, listed.estimate.notes, listed.estimate.comparison], ['substance', 0, 0, 2]);
  start(b);
  const step = next(b);
  assert.equal(step.step, 'compare');
  const { chapters, madeBefore } = told(step);
  assert.equal(chapters[2]!.title, TITLES[0]);
  // the kept notes point at the paragraphs where their words stand now
  for (const chapter of chapters) for (const entry of chapter.notes['claims']!) assert.ok(rowsIn(chapter.text).find((row) => row.p === entry.p)!.text.includes(entry.quote));
  assert.match(madeBefore[0]!.body, /איזו שנה נכונה/u);
  const [remark] = commentsOf(b);
  assert.equal(remark!.status, 'open');
  assert.equal(dumpArticle(join(b.root, 'book.review-1.docx')).find((row) => row.part === 'body' && row.p === remark!.p)!.text.includes('1890'), true);
});

test('chapter files that changed places by their names keep their own comments', { skip }, () => {
  const b = book('folder'); list(b); start(b);
  finish(b, { reviewer: (agent, rows) => agent.reviewer === 'flow' && rows[0]!.text === TITLES[0] ? [{ reviewer: 'flow', kind: 'problem', category: 'transition', severity: 'medium', ...place(rows, 'סמל של גבול'), body: 'הערה על השער' }] : undefined });
  const folder = join(b.root, 'book');
  const swap = (from: string, to: string): void => { for (const name of readdirSync(folder).filter((one) => one.startsWith(from))) renameSync(join(folder, name), join(folder, `${to}${name.slice(from.length)}`)); };
  swap('1-', 'x-'); swap('2-', '1-'); swap('x-', '2-');
  const listed = list(b);
  assert.equal(listed.moved, true);
  assert.deepEqual(listed.chapters.map((chapter) => chapter.title), [TITLES[1], TITLES[0], TITLES[2]]);
  start(b);
  assert.deepEqual(finish(b).steps, ['compare', 'done']);
  assert.deepEqual(commentsOf(b, 'book/2-פרק.docx').map((c) => c.body), ['הערה על השער']);
  assert.deepEqual(commentsOf(b, 'book/1-פרק.docx'), []);
  assert.equal(loadState(openStore(b.root, join(folder, '2-פרק.docx'))).file!.path, 'book/2-פרק.review-1.docx');
});

test('the language round writes one Word file for the book, and our own suggestions do not count as a change', { skip }, () => {
  const b = book('file'); list(b); start(b); finish(b);
  const listed = list(b);
  assert.equal(listed.round, 'language');
  start(b);
  const { steps } = finish(b, { reviewer: (agent, rows) => {
    const row = rows.find((one) => one.text.includes('סמל של'));
    return agent.reviewer === 'hebrew' && row ? [{ reviewer: 'hebrew', kind: 'problem', category: 'wording', severity: 'medium', ...place(rows, 'סמל של'), body: 'אפשר לקצר', replacement: 'סמלו של' }] : undefined;
  } });
  assert.deepEqual(steps, [...TITLES.map((title) => `chapter ${title}`), 'done']);
  assert.deepEqual(copies(b.root), ['book.review-1.docx']);
  assert.equal(xml(join(b.root, 'book.review-1.docx'), 'word/document.xml').match(/<w:ins /gu)!.length, 2);
  const after = list(b);
  assert.equal(after.round, null, after.why);
  assert.match(after.why, /both rounds have run/u);
});

test('a text made by taking or leaving our suggestions is the same text, and any other change is not', () => {
  const ours = [{ quote: 'גדול מאוד', replacement: 'גדול' }, { quote: 'בית', replacement: 'הבית' }];
  assert.ok(onlyOurs('בית גדול מאוד עמד כאן', 'הבית גדול עמד כאן', ours));
  assert.ok(onlyOurs('הבית גדול עמד כאן', 'הבית גדול מאוד עמד כאן', ours));
  assert.ok(!onlyOurs('בית גדול מאוד עמד כאן', 'הבית גדול עמד שם', ours));
  assert.ok(onlyOurs('מילה מיותרת כאן', 'מילה כאן', [{ quote: ' מיותרת', replacement: '' }]));
  assert.ok(!onlyOurs('א', 'ב', []));
});

test('notes with a quote that is not in the chapter are asked for once more, and what is still wrong is left out', { skip }, () => {
  const b = book('folder'); list(b); start(b);
  for (let i = 0; i < 3; i += 1) { answerReviewers(next(b)); collectStep(b.at, {}); judge(b); }
  const step = next(b);
  assert.equal(step.step, 'notes');
  answerNotes(step);
  const [agent] = step.agents!; const rows = rowsIn(/The chapter: (.+)/u.exec(agent!.prompt)![1]!);
  const wrong = { ...notesOf(rows), questions: [{ text: 'שאלה', part: 'body', p: rows[1]!.p, quote: 'מילים שאינן בפרק' }] };
  save(agent!.answer, wrong);
  const got = collectStep(b.at, {}) as { notes: string[]; retry: Agent[] };
  assert.equal(got.retry.length, 1);
  assert.match(readFileSync(/listed in: (.+)/u.exec(got.retry[0]!.prompt)![1]!, 'utf8'), /מילים שאינן בפרק/u);
  save(got.retry[0]!.answer, wrong);
  collectStep(b.at, { retry: true });
  assert.equal(next(b).step, 'compare');
  const compare = next(b); // stopped before the reviewer answered: it is asked again
  assert.equal(compare.step, 'compare');
  const { chapters } = told(compare);
  assert.deepEqual(chapters.map((chapter) => chapter.notes['questions']), [[], [], []]);
  assert.equal(chapters[0]!.notes['claims']!.length, 1);
  // an answer of the comparison that cannot be used is asked for once more; without one the author is told
  writeFileSync(compare.agents![0]!.answer.replace(/[^/\\]+$/u, (name) => { mkdirSync(dirname(compare.agents![0]!.answer), { recursive: true }); return name; }), 'no', 'utf8');
  assert.equal((collectStep(b.at, {}) as { retry: Agent[] }).retry.length, 1);
  assert.match(next(b).message!, /not compared yet/u);
  assert.equal(list(b).estimate.comparison, 2);
});

test('a chapter file whose name looks like an option is converted, never read as one', { skip }, () => {
  const b = book('folder');
  writeFileSync(join(b.root, 'book', '-o x.md'), '# אפשרויות\n\nטקסט עם הערה.[^1]\n\n[^1]: ראו שם, עמ\' 9.\n', 'utf8');
  writeFileSync(join(b.root, 'book', '--version.md'), '# גרסאות\n\nטקסט.\n', 'utf8');
  const listed = list(b);
  const odd = listed.chapters.find((chapter) => chapter.title === 'אפשרויות')!;
  assert.equal(odd.word, 'book/-o x.docx');
  assert.match(xml(join(b.root, odd.word), 'word/footnotes.xml'), /ראו שם/u);
  assert.equal(listed.chapters.find((chapter) => chapter.title === 'גרסאות')!.word, 'book/--version.docx');
  assert.ok(!existsSync(join(b.root, 'book', 'x.docx')) && !existsSync(join(b.root, 'book', ' x.md')));
});

test('a picture the sandbox keeps out of the Word file is told to the author', { skip }, () => {
  const b = book('folder');
  writeFileSync(join(b.root, 'secret.png'), 'x');
  writeFileSync(join(b.root, 'book', '3-תמונה.md'), '# תמונה\n\nטקסט ![איור](../secret.png)\n', 'utf8');
  const chapter = list(b).chapters.find((one) => one.title === 'תמונה') as { warning?: string };
  assert.match(chapter.warning!, /pictures of 3-תמונה\.md/u);
});

test('a record of the book that is not ours is refused, and nothing outside the review folder is touched', { skip }, () => {
  const b = book('file'); list(b); start(b); next(b);
  const file = join(b.at.dir, 'book.json'); const good = readFileSync(file, 'utf8');
  const outside = join(b.root, 'mine'); mkdirSync(outside); writeFileSync(join(outside, 'keep.txt'), 'שלי');
  type Raw = { chapters: Record<string, unknown>[]; run: Record<string, unknown> };
  const changes: ((raw: Raw) => void)[] = [
    (raw) => { raw.chapters[0]!['id'] = '../../../mine'; }, (raw) => { raw.chapters[0]!['id'] = 'ch-12345678/..'; }, (raw) => { raw.chapters[1]!['hash'] = '../../../../mine/keep'; },
    (raw) => { raw.chapters[0]!['read'] = { logic: '/etc/passwd' }; }, (raw) => { raw.chapters[0]!['notes'] = { made: '..', seen: '..' }; }, (raw) => { raw.chapters[0]!['stem'] = '../mine/keep'; },
    (raw) => { raw.chapters[1]!['id'] = raw.chapters[0]!['id']; }, (raw) => { raw.run['id'] = '../../mine'; }, (raw) => { raw.run['tried'] = ['../x']; }, (raw) => { raw.run['toBuild'] = ['mine']; },
    (raw) => { raw.run['current'] = { step: 'notes', ids: ['../x'], collected: false, checks: 0 }; },
  ];
  for (const change of changes) {
    const raw = JSON.parse(good) as Raw; change(raw); writeFileSync(file, JSON.stringify(raw), 'utf8');
    for (const command of [() => list(b), () => start(b), () => next(b)]) assert.throws(command, /damaged or was changed by hand/u, change.toString());
  }
  writeFileSync(file, good.slice(0, 40), 'utf8');
  assert.throws(() => next(b), /damaged/u);
  writeFileSync(file, good, 'utf8');
  assert.equal(next(b).step, 'chapter', 'our own record is accepted');
  assert.deepEqual(readdirSync(outside), ['keep.txt']);
});

test('a link that leads out of the review folder is refused before anything is deleted or written', { skip: skip || (process.platform === 'win32' && 'links need rights on Windows') }, () => {
  const b = book('file'); list(b);
  const outside = join(b.root, 'mine'); mkdirSync(outside); writeFileSync(join(outside, 'keep.txt'), 'שלי');
  // the folder of every chapter's round, then the notes, then the whole review folder
  start(b);
  symlinkSync(outside, join(b.at.folder, 'rounds'));
  assert.throws(() => next(b), /leads outside/u);
  rmSync(join(b.at.folder, 'rounds'));
  for (let i = 0; i < 3; i += 1) { answerReviewers(next(b)); collectStep(b.at, {}); judge(b); }
  symlinkSync(outside, join(b.at.dir, 'notes'));
  assert.throws(() => next(b), /leads outside/u);
  assert.deepEqual(readdirSync(outside), ['keep.txt']);

  const reviews = join(b.root, '.academic-helper', 'reviews', 'x-1');
  assert.equal(inReview(join(reviews, 'round', 'a.json')), join(reviews, 'round', 'a.json'));
  for (const path of [join(reviews, '..', '..', 'profile.md'), join(b.root, 'mine'), join(reviews, '..')]) assert.throws(() => inReview(path), /not inside the review folder/u, path);
  symlinkSync(join(b.root, 'nowhere'), join(b.root, '.academic-helper', 'reviews', 'x-2'));
  assert.throws(() => inReview(join(b.root, '.academic-helper', 'reviews', 'x-2', 'a.json')), /leads outside/u);

  const elsewhere = mkdtempSync(join(tmpdir(), 'aw-elsewhere-')); writeFileSync(join(elsewhere, 'a.md'), ONE);
  assert.throws(() => bookAt(b.root, elsewhere), /inside the project folder/u);
  symlinkSync(elsewhere, join(b.root, 'linked'));
  assert.throws(() => bookAt(b.root, 'linked'), /inside the project folder/u);
  renameSync(join(b.root, 'book.docx'), join(elsewhere, 'book.docx')); symlinkSync(join(elsewhere, 'book.docx'), join(b.root, 'book.docx'));
  assert.throws(() => list(b), /inside the project folder/u, 'the Word file that is opened, not only the name that was given');
});

test('Gemini reads a whole book under one dollar limit, stops at it, and says how to go on', { skip }, async () => {
  const b = book('file');
  const listed = prepareBook(b.at, { geminiOnly: true }) as Listed;
  assert.match(listed.estimate.message, /1\.50 dollars for the whole book run/u);
  assert.match(listed.estimate.message, /always runs on Claude/u);
  start(b, 'substance', true);
  const runs = new Set<string>(); let calls = 0;
  __setTransport(async (request) => {
    calls += 1; runs.add(request.step);
    if (calls > 3) throw new AwError('CAP_REACHED', request.step, 'maxUsd');
    return { text: JSON.stringify({ comments: [] }), finishReason: 'STOP', usage: { in: 100, out: 10 } };
  });
  const step = next(b);
  assert.deepEqual(step.gemini, ['logic', 'flow']);
  assert.equal((await geminiChapter(b.at)).stopped, false);
  next(b);
  assert.equal((await geminiChapter(b.at)).stopped, true);
  // both chapters are charged to the one run of the book
  const charged = readdirSync(join(b.root, '.academic-helper', 'runs')).filter((run) => existsSync(join(b.root, '.academic-helper', 'runs', run, 'charges.jsonl')));
  assert.equal(charged.length, 1);
  const stopped = next(b);
  assert.equal(stopped.step, 'stopped');
  assert.match(stopped.message!, /dollar limit[\s\S]*without --gemini-only/u);
  // with Claude the finished reviewers are not run again
  start(b);
  const claude = next(b);
  assert.equal(claude.chapter!.title, TITLES[0]);
  assert.deepEqual(claude.agents!.map((agent) => agent.reviewer), ['scorecard']);
});

for (const kind of ['file', 'folder'] as const) test(`${kind}: revise answers a chapter's own comments first, and the remark on two chapters last, with both places in view`, { skip }, () => {
  const b = book(kind); list(b); start(b);
  finish(b, {
    reviewer: (agent, rows) => agent.reviewer === 'logic' && rows[0]!.text === TITLES[2] ? [{ reviewer: 'logic', kind: 'problem', category: 'reasoning-gap', severity: 'medium', ...place(rows, 'מכאן שהעיר איחרה להיבנות'), body: 'מה הקשר?' }]
      : agent.reviewer === 'flow' && rows[0]!.text === TITLES[1] ? [{ reviewer: 'flow', kind: 'problem', category: 'transition', severity: 'medium', ...place(rows, 'סמל של כוח'), body: 'איך הגענו לכוח?' }] : undefined,
    comparison: (step) => [yearRemark(step)],
  });
  const store = openStore(b.root, join(b.root, list(b).chapters[2]!.word));
  const plan = prepareRevision(store) as { responder: Agent | null; responders?: Agent[] };
  const first = plan.responders ?? [plan.responder!];
  assert.equal(first.length, kind === 'file' ? 2 : 1); // a responder for each chapter with comments
  type Asked = { id: string; category: string; p: number; quote: string };
  const asked = (agent: Agent): Asked[] => JSON.parse(readFileSync(/The open comments: (.+)/u.exec(agent.prompt)![1]!, 'utf8')) as Asked[];
  for (const agent of first) {
    const rows = rowsIn(/The article: (.+)/u.exec(agent.prompt)![1]!);
    assert.equal(rows.filter((row) => row.heading !== null).length, 1, 'one chapter at a time');
    assert.ok(asked(agent).every((c) => c.category !== 'fact-mismatch'));
    save(agent.answer, { outcomes: asked(agent).map((c) => c.category === 'reasoning-gap'
      ? { id: c.id, outcome: 'suggest', reply: 'רוכך', touchesCitation: false, edits: [{ part: 'body', p: c.p, quote: 'מכאן שהעיר', replacement: 'ייתכן שהעיר' }] } : { id: c.id, outcome: 'answer', reply: 'כך.' }) });
  }
  const last = checkAnswer(store) as { ready: boolean; responder: Agent };
  const [remark] = asked(last.responder);
  assert.equal(remark!.category, 'fact-mismatch');
  assert.equal(asked(last.responder).length, 1);
  const seen = [...last.responder.prompt.matchAll(/: (\/.+\.jsonl)$/gmu)].map((match) => readFileSync(match[1]!, 'utf8')).join('');
  assert.match(seen, /נבנה בשנת 1890/u);
  assert.match(seen, /נבנה בשנת 1870/u);
  assert.match(readFileSync(/must not be overlapped: (.+)/u.exec(last.responder.prompt)![1]!, 'utf8'), /ייתכן שהעיר/u);
  save(last.responder.answer, { outcomes: [{ id: remark!.id, outcome: 'ask-author', reply: 'איזו שנה נכונה, 1870 או 1890?' }] });
  let ready = checkAnswer(store) as { ready: boolean; groups?: { group: string; count: number }[] };
  if (!ready.ready) ready = auditAnswer(store) as typeof ready;
  assert.equal(ready.groups!.find((group) => group.group === 'questions')!.count, 1);
  const built = buildRevision(store, { confirmUnchecked: ['all'] }) as { wrote: boolean; word: string };
  assert.equal(built.wrote, true);
  assert.match(built.word, kind === 'file' ? /book\.review-2\.docx$/u : /10-פרק\.review-3\.docx$/u);
  assert.match(xml(join(b.root, built.word)), /1870 או 1890/u);
  assert.match(xml(join(b.root, built.word), 'word/document.xml'), /ייתכן/u);
  // the revision is ours, so the argument round does not start over
  assert.notEqual(list(b).round, 'substance');
});

test('the second try on a remark about two chapters sees the other chapter too, and is refused while nothing waits for it', { skip }, () => {
  const b = book('folder'); list(b); start(b);
  finish(b, { comparison: (step) => [yearRemark(step)] });
  const store = openStore(b.root, join(b.root, list(b).chapters[2]!.word));
  assert.throws(() => prepareRevision(store, { run: 'my run' }), /name given with --run/u);
  const { responder } = prepareRevision(store) as { responder: Agent };
  assert.throws(() => checkAnswer(store, { retry: true }), /no comment waits for a second answer/u);
  const [remark] = JSON.parse(readFileSync(/The open comments: (.+)/u.exec(responder.prompt)![1]!, 'utf8')) as { id: string; p: number }[];
  save(responder.answer, { outcomes: [{ id: remark!.id, outcome: 'suggest', reply: 'תוקן', touchesCitation: false, edits: [{ part: 'body', p: remark!.p, quote: 'אין מילים כאלה', replacement: 'x' }] }] });
  const { retry } = checkAnswer(store) as { retry: Agent };
  const other = /The other chapter, where secondQuote\.file is .+?: (.+)/u.exec(retry.prompt);
  assert.match(readFileSync(other![1]!, 'utf8'), /נבנה בשנת 1870/u);
  assert.match(retry.prompt, /Edits can be made only in the article file/u);
  save(retry.answer, { outcomes: [{ id: remark!.id, outcome: 'ask-author', reply: 'איזו שנה נכונה?' }] });
  const ready = checkAnswer(store, { retry: true }) as { groups: { group: string; count: number }[] };
  assert.deepEqual(ready.groups.map(({ group, count }) => [group, count]), [['questions', 1]]);
});

test('a retry on one chapter leaves the remark on two chapters to its own responder', { skip }, () => {
  const b = book('folder'); list(b); start(b);
  finish(b, {
    reviewer: (agent, rows) => agent.reviewer === 'logic' && rows[0]!.text === TITLES[2] ? [{ reviewer: 'logic', kind: 'problem', category: 'reasoning-gap', severity: 'medium', ...place(rows, 'מכאן שהעיר איחרה להיבנות'), body: 'מה הקשר?' }] : undefined,
    comparison: (step) => [yearRemark(step)],
  });
  const store = openStore(b.root, join(b.root, list(b).chapters[2]!.word));
  const plan = prepareRevision(store) as { responder: Agent };
  save(plan.responder.answer, { outcomes: [] });
  const { retry } = checkAnswer(store) as { retry: Agent };
  save(retry.answer, { outcomes: [] });
  const last = checkAnswer(store, { retry: true }) as { responder: Agent };
  assert.ok(last.responder);
  assert.throws(() => checkAnswer(store, { retry: true }), /no comment waits for a second answer/u);
  const [remark] = JSON.parse(readFileSync(/The open comments: (.+)/u.exec(last.responder.prompt)![1]!, 'utf8')) as { id: string }[];
  save(last.responder.answer, { outcomes: [{ id: remark!.id, outcome: 'ask-author', reply: 'איזו שנה נכונה?' }] });
  const ready = checkAnswer(store) as { groups: { count: number }[] };
  assert.equal(ready.groups.reduce((sum, group) => sum + group.count, 0), 2);
});

test('a second passage that leads out of the project is not looked for there', { skip }, () => {
  const b = book('folder'); list(b); start(b);
  finish(b, { comparison: (step) => [yearRemark(step)] });
  const store = openStore(b.root, join(b.root, list(b).chapters[2]!.word));
  const events = join(store.folder, 'events.jsonl');
  const away = join(b.root, '..', 'away'); mkdirSync(away);
  writeFileSync(join(away, 'other.docx'), 'mine');
  const named = [...loadState(store).comments.values()].find((c) => c.secondQuote?.file)!.secondQuote!.file!;
  writeFileSync(events, readFileSync(events, 'utf8').replaceAll(JSON.stringify(named), JSON.stringify('../away/ch.docx')), 'utf8');
  const { responder } = prepareRevision(store) as { responder: Agent };
  assert.doesNotMatch(responder.prompt, /The other chapter, where/u);
});

test('long opening pages are a chapter for revise as they are for the review', { skip }, () => {
  const b = book('file', [`${'מילה '.repeat(thresholds.review.bookOpeningWords)}\n`, ...CHAPTERS]); list(b); start(b);
  const store = openStore(b.root, join(b.root, 'book.md'));
  const all = dumpArticle(join(b.root, list(b).chapters[0]!.word));
  assert.deepEqual(chaptersIn(store, all)!.map((chapter) => chapter.title), ['לפני הפרק הראשון', ...TITLES]);
  assert.deepEqual(chaptersIn(store, all)![0]!.rows, look(b.at, undefined).chapters[0]!.rows);
});

test('the author chooses the chapters and the order of the files, and a new file has to be confirmed', { skip }, () => {
  const b = book('folder');
  const ids = list(b).chapters.map((chapter) => chapter.id);
  confirmBook(b.at, { geminiOnly: false, ids: [ids[2]!, ids[0]!] });
  const listed = list(b);
  assert.deepEqual(listed.chapters.map((chapter) => [chapter.title, chapter.leftOut ?? false]), [[TITLES[2], false], [TITLES[0], false], [TITLES[1], true]]);
  assert.equal(next(b).chapter!.title, TITLES[2]);
  writeFileSync(join(b.root, 'book', '3-פרק.md'), '# פרק חדש\n\nטקסט חדש.\n', 'utf8');
  assert.throws(() => next(b), /not the ones the author confirmed/u);
  assert.equal(list(b).chapters.find((chapter) => chapter.isNew)!.title, 'פרק חדש');
  const file = book('file'); const order = list(file).chapters.map((chapter) => chapter.id);
  assert.throws(() => confirmBook(file.at, { geminiOnly: false, ids: [order[1]!, order[0]!] }), /move the chapters there/u);
});

test('a chapter file that is open in Word stops the command, and nothing finished is lost', { skip }, async () => {
  const b = book('folder'); list(b); start(b);
  const step = next(b);
  answerReviewers(step, (agent, rows) => agent.reviewer === 'logic' ? [{ reviewer: 'logic', kind: 'problem', category: 'undefined-term', severity: 'medium', ...place(rows, 'סמל של גבול'), body: 'איזה גבול?' }] : undefined);
  collectStep(b.at, {}); judge(b);
  const owner = join(b.root, 'book', `~$${'1-פרק.docx'}`);
  writeFileSync(owner, '');
  const err: string[] = []; const write = process.stderr.write.bind(process.stderr);
  process.stderr.write = ((chunk: string) => { err.push(chunk); return true; }) as typeof process.stderr.write;
  try { assert.equal(await runBookCli(['next', '--book', 'book']), 3); } finally { process.stderr.write = write; }
  assert.match(err.join(''), /1-פרק\.docx" is open in Word/u);
  rmSync(owner);
  assert.equal(next(b).chapter!.title, TITLES[1]);
  assert.deepEqual(copies(join(b.root, 'book')), ['1-פרק.review-1.docx']);
  assert.equal(look(b.at, undefined).chapters.length, 3);
  assert.equal(basename(b.at.dir), 'book');
});

test('the readings of texts that no chapter has any more are removed', { skip }, () => {
  const b = book('folder'); list(b);
  const dumps = join(b.at.dir, 'dumps');
  const first = readdirSync(dumps);
  assert.equal(first.length, 3);
  const word = join(b.root, 'book', '2-פרק.docx');
  inWord(word, `x = x.replace('בחצר', 'בגינה')`);
  list(b);
  const second = readdirSync(dumps);
  assert.equal(second.length, 3);
  assert.equal(second.filter((name) => first.includes(name)).length, 2);
});

test('a chapter whose latest copy is gone stops the book, and nothing is read from its first file instead', { skip }, () => {
  const b = book('folder'); list(b); start(b);
  finish(b, { reviewer: (agent, rows) => agent.reviewer === 'flow' && rows[0]!.text === TITLES[0] ? [{ reviewer: 'flow', kind: 'problem', category: 'transition', severity: 'medium', ...place(rows, 'סמל של גבול'), body: 'הערה על השער' }] : undefined });
  const folder = join(b.root, 'book');
  const store = openStore(b.root, join(folder, '1-פרק.docx')); const events = join(store.folder, 'events.jsonl'); const before = readFileSync(events);
  rmSync(join(folder, '1-פרק.review-1.docx'));
  assert.throws(() => list(b), /1-פרק\.review-1\.docx, and it is not there\. Put it back/u);
  assert.throws(() => start(b, 'language'), /it is not there/u);
  assert.deepEqual(readFileSync(events), before);
});
