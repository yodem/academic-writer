// After drafting, every edit is a suggestion. `aw suggest` turns what used to be rewritten in place into tracked
// suggestions and comments on the article's Word file, through the review store:
//   finish   the synthesis edits `aw synthesize` saved, the citation notes, the punctuation findings and listed fixes
//   audit    keeps the auditor's "needs review" notes and failed paragraphs, away from the draft text
//   text     the current Word file as text for `aw edit`, footnote marks as [^w1]
//   compare  the difference between that text and what `aw edit` returned
// Nothing here writes article text into a draft or over a Word file. An edit that cannot be placed is listed.
// Article and comment text is the author's data: it goes to files and the result, never to activity events.
import { existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, relative, resolve } from 'node:path';
import { addComments, importRead, knownForRead, loadState, markApplied, openStore, reviewFolder, shapeProblems, splitName, textsOf, writable, type NewComment, type Paragraph, type ReadResult, type Store, type StoredComment } from './comments.ts';
import { inProject, projectDir } from './paths.ts';
import { runScript } from './python.ts';
import { dumpArticle, parseAnswer, settleWord, wordOwnerFile, type Take, type WordChoice } from './review-run.ts';
import { draftFileOf, inWork, isWork, runFolderOf, writeWork } from './work-files.ts';
import { applyNext, strayCopies } from './writes.ts';

const fail = (reason: string): Error => new Error(`ERROR suggest: ${reason}`);
const readText = (path: string): string => readFileSync(path, 'utf8').replace(/^\uFEFF/u, '');
const writeJson = (path: string, value: unknown): void => writeWork(path, `${JSON.stringify(value, null, 2)}\n`);
const readJson = <T>(path: string, otherwise: T): T => existsSync(path) ? JSON.parse(readText(path)) as T : otherwise;
const slashed = (path: string): string => path.replace(/\\/gu, '/');
const HEBREW = /[\u05d0-\u05ea]/u;

// ---------------------------------------------------------------- text

const INVISIBLE = /[\u00ad\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/gu;
const BREAKS = /\n\s*\n/gu;
/** A token or paragraph as compared: without direction marks, every space plain, and line breaks in a row as one. */
const plain = (text: string): string => text.replace(INVISIBLE, '').replace(BREAKS, '\n').replace(/\s/gu, ' ');
const same = (text: string): string => plain(text).replace(/ +/gu, ' ').trim().normalize('NFC');

const DEFINITION = /^\s*\[\^[^\]]+\]:.*$/u;
const MARKER = /\[\^([^\]]+)\]/gu;
/** The paragraphs of a draft or passage, footnote definitions left out: the same split `aw docx` makes. */
export function paragraphsOf(raw: string): string[] {
  return raw.split(/\r?\n/u).filter((line) => !DEFINITION.test(line)).join('\n').split(/\n\s*\n/u).map((part) => part.trim()).filter(Boolean);
}
const definitionsOf = (raw: string): string[] => raw.split(/\r?\n/u).filter((line) => DEFINITION.test(line)).map((line) => line.trim()).sort();
const markerIds = (text: string): string[] => [...text.matchAll(MARKER)].map((match) => match[1]!);
const segmentsOf = (text: string): string[] => text.split(MARKER).filter((_, index) => index % 2 === 0);
const unmarked = (text: string): string => segmentsOf(text).join('');

// ---------------------------------------------------------------- the difference between two texts

export type Change = { start: number; end: number; replacement: string };
type Hunk = { a: number; b: number; c: number; d: number };
const tokensOf = (text: string): string[] => text.match(/\s+|\S+/gu) ?? [];

/** The separate changes between two pieces of text, in offsets of the first, on word borders. Every change
 * holds at least one word of the first text, as a suggestion must; null when there is no word to hold it. */
export function changesBetween(before: string, after: string): Change[] | null {
  const a = tokensOf(before); const b = tokensOf(after);
  const x = a.map(plain); const y = b.map(plain);
  const lcs = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i -= 1) for (let j = b.length - 1; j >= 0; j -= 1) lcs[i]![j] = x[i] === y[j] ? lcs[i + 1]![j + 1]! + 1 : Math.max(lcs[i + 1]![j]!, lcs[i]![j + 1]!);
  const hunks: Hunk[] = [];
  let i = 0; let j = 0; let open: Hunk | null = null;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && x[i] === y[j]) { open = null; i += 1; j += 1; continue; }
    if (!open) { open = { a: i, b: i, c: j, d: j }; hunks.push(open); }
    if (j >= b.length || (i < a.length && lcs[i + 1]![j]! >= lcs[i]![j + 1]!)) { i += 1; open.b = i; } else { j += 1; open.d = j; }
  }
  const word = (index: number): boolean => /\S/u.test(a[index] ?? '');
  const holdsWord = (h: Hunk): boolean => a.slice(h.a, h.b).some((token) => /\S/u.test(token));
  const merged: Hunk[] = [];
  const push = (h: Hunk): void => {
    const last = merged[merged.length - 1];
    // two changes with only a space between them are one change to the reader
    if (last && (h.a <= last.b || !a.slice(last.b, h.a).some((token) => /\S/u.test(token)))) { last.b = Math.max(last.b, h.b); last.d = Math.max(last.d, h.d); } else merged.push({ ...h });
  };
  hunks.forEach(push);
  // an addition or a change of spaces alone borrows the word before it, or else the word after
  const widened = merged.map((h): Hunk | null => {
    if (holdsWord(h)) return h;
    let at = h.a - 1;
    while (at >= 0 && !word(at)) at -= 1;
    if (at >= 0) return { a: at, b: h.b, c: h.c - (h.a - at), d: h.d };
    at = h.b;
    while (at < a.length && !word(at)) at += 1;
    return at < a.length ? { a: h.a, b: at + 1, c: h.c, d: h.d + (at + 1 - h.b) } : null;
  });
  if (widened.includes(null)) return null;
  const last: Hunk[] = [];
  for (const h of widened as Hunk[]) {
    const prior = last[last.length - 1];
    if (prior && h.a < prior.b) { prior.b = Math.max(prior.b, h.b); prior.d = Math.max(prior.d, h.d); } else last.push({ ...h });
  }
  const offset = [0];
  for (const token of a) offset.push(offset[offset.length - 1]! + token.length);
  return last.map((h) => ({ start: offset[h.a]!, end: offset[h.b]!, replacement: b.slice(h.c, h.d).join('') }));
}

/** The changes of one paragraph, none across a footnote mark: `marks` are offsets in `text`, and `after` holds
 * one segment between each two of them. */
export function paragraphChanges(text: string, marks: number[], after: string[]): Change[] | null {
  if (after.length !== marks.length + 1) return null;
  const borders = [0, ...marks, text.length];
  const changes: Change[] = [];
  for (let index = 0; index < after.length; index += 1) {
    const from = borders[index]!;
    const own = text.slice(from, borders[index + 1]);
    // the spaces at the edges of a segment are the Word file's own
    const wanted = /^\s*/u.exec(own)![0] + after[index]!.trim() + /\s*$/u.exec(own.trimStart())![0];
    if (plain(own) === plain(wanted)) continue;
    const found = changesBetween(own, wanted);
    if (!found) return null;
    changes.push(...found.map((change) => ({ ...change, start: change.start + from, end: change.end + from })));
  }
  return changes;
}

/** Word may put a footnote mark on the other side of a punctuation mark than the draft did; the new text's
 * segments are moved the same way, so that the move itself is not proposed as a change. */
function alignMarks(before: string[], after: string[], marks: number[]): string[] {
  const out = [...after];
  let at = 0;
  for (let index = 0; index < marks.length; index += 1) {
    at += before[index]!.length;
    const delta = marks[index]! - at;
    if (delta < 0 && out[index]!.endsWith(before[index]!.slice(delta))) {
      out[index + 1] = out[index]!.slice(delta) + out[index + 1]!;
      out[index] = out[index]!.slice(0, delta);
    } else if (delta > 0 && out[index + 1]!.startsWith(before[index + 1]!.slice(0, delta))) {
      out[index] = out[index]! + out[index + 1]!.slice(0, delta);
      out[index + 1] = out[index + 1]!.slice(delta);
    }
  }
  return out;
}

const occurrenceAt = (text: string, quote: string, start: number): number => {
  let count = 0;
  for (let at = text.indexOf(quote); at >= 0 && at <= start; at = text.indexOf(quote, at + 1)) count += 1;
  return count;
};

// ---------------------------------------------------------------- the Word file

function python(script: string, args: string[]): { status: number; stdout: string; stderr: string } {
  const result = runScript(script, args);
  if (result.error) throw fail(result.error.message);
  return result;
}
const jsonLines = <T>(text: string): T[] => text.split('\n').filter((line) => line.trim()).map((line) => JSON.parse(line) as T);

/** The article's Word file: the one the review recorded and no other, or, when it recorded none, the file itself, else the Word file beside the Markdown. */
export function wordFileOf(store: Store): string | null {
  const article = resolve(store.project, store.article);
  const recorded = loadState(store).file;
  if (recorded) {
    if (existsSync(resolve(store.project, recorded.path))) return resolve(store.project, recorded.path);
    throw fail(`the current Word file of this article is ${recorded.path}, and it is not there. Put it back, or name another Word file of it.`);
  }
  const own = /\.docx$/iu.test(article) ? article : join(dirname(article), `${splitName(article).stem}.docx`);
  return existsSync(own) ? own : null;
}

/** Takes over what the author did in the Word file, which is the current one from here on. */
function readBack(store: Store, word: string, paragraphs: Paragraph[]): void {
  const known = join(store.folder, 'known.json');
  writeJson(known, knownForRead(loadState(store)));
  const read = python('docx_review.py', ['read', word, '--known', known]);
  if (read.status !== 0) throw fail(read.stderr.trim() || `${basename(word)} could not be read`);
  importRead(store, JSON.parse(read.stdout) as ReadResult, textsOf(paragraphs), word);
}
type Open = { word: string; paragraphs: Paragraph[]; marks: Map<number, number[]>; notes: Map<number, (string | null)[]> };
/** The Word file as it is now; what the author did in it goes into the store first. */
function openWord(store: Store): Open {
  const word = wordFileOf(store);
  if (!word) throw fail(`there is no Word file for ${basename(store.article)}`);
  inProject(store.project, word, 'suggest');
  if (wordOwnerFile(word)) throw fail(`the file "${basename(word)}" is open in Word. Save it, close it and run this again.`);
  const paragraphs = dumpArticle(word);
  const state = loadState(store);
  if (state.file || state.comments.size) readBack(store, word, paragraphs);
  const marks = python('docx_marks.py', [word]);
  if (marks.status !== 0) throw fail(marks.stderr.trim() || `${basename(word)} could not be read`);
  const rows = jsonLines<{ p: number; marks: number[]; notes: (string | null)[] }>(marks.stdout);
  return { word, paragraphs, marks: new Map(rows.map((row) => [row.p, row.marks])), notes: new Map(rows.map((row) => [row.p, row.notes])) };
}
const bodyOf = (open: Open): Paragraph[] => open.paragraphs.filter((item) => item.part === 'body');

// ---------------------------------------------------------------- into the store and into Word

export type Missed = { what: string; why: string; wanted?: string };
type Batch = { comments: NewComment[]; missed: Missed[] };
type Note = Pick<NewComment, 'reviewer' | 'category' | 'severity' | 'body'>;

/** One suggestion per change, each with the reason. */
function propose(batch: Batch, paragraph: Paragraph, changes: Change[], note: Note): void {
  for (const change of changes) {
    const quote = paragraph.text.slice(change.start, change.end);
    batch.comments.push({ ...note, kind: 'problem', part: 'body', p: paragraph.p, quote, occurrence: occurrenceAt(paragraph.text, quote, change.start), replacement: change.replacement });
  }
}
function remark(batch: Batch, paragraph: Paragraph, quote: string, note: Note): void {
  batch.comments.push({ ...note, kind: 'problem', part: 'body', p: paragraph.p, quote, occurrence: 1 });
}
const firstWords = (text: string): string => /^\s*(?:\S+\s*){1,6}/u.exec(text)?.[0].trim() ?? text;

export type Written = { word: string; wrote: boolean; suggestions: number; comments: number; notApplied: Missed[]; warnings?: string[] };
/** Records the batch and writes what is not in Word yet into the next review copy. `asked`: the author asked for these changes now, which wins over an earlier rejection. */
function write(store: Store, open: Open, batch: Batch, asked = false): Written {
  const warnings = strayCopies(store);
  const texts = textsOf(open.paragraphs);
  const first = addComments(store, batch.comments, texts, undefined, asked ? { asked } : { skipRejected: true });
  const missed = [...batch.missed];
  const before = first.unchanged.flatMap((id) => { const c = loadState(store).comments.get(id); return c?.status === 'rejected' && c.replacement !== undefined ? [c] : []; });
  for (const c of [...before, ...(first.rejectedBefore ?? [])]) missed.push({ what: c.quote, why: 'you already rejected this change, so it is not suggested again', wanted: c.replacement ?? '' });
  const again: NewComment[] = [];
  for (const refusal of first.refused) {
    const { replacement, ...comment } = batch.comments[refusal.index]!;
    // a change the store will not make is still shown, as a comment with the wording
    if (replacement !== undefined && refusal.code === 'inside-quotation') again.push({ ...comment, body: `${comment.body}\n${HEBREW.test(comment.quote) ? 'הצעה' : 'Suggestion'}: "${replacement}"` });
    missed.push({ what: comment.quote, why: refusal.message, ...(replacement === undefined ? {} : { wanted: replacement }) });
  }
  const second = addComments(store, again, texts);
  const state = loadState(store);
  const ids = new Set([...first.added, ...first.unchanged, ...second.added, ...second.unchanged]);
  const take = [...ids].flatMap((id): StoredComment[] => { const c = state.comments.get(id); return c && writable(c) ? [c] : []; });
  const shown = (path: string): string => slashed(relative(store.project, path));
  if (!take.length) return { word: shown(open.word), wrote: false, suggestions: 0, comments: 0, notApplied: missed, ...(warnings.length ? { warnings } : {}) };
  const author = (c: StoredComment): string => `${c.reviewer === 'citations' ? 'Citations' : 'Editor'} (Claude)`;
  const spot = (c: StoredComment): object => ({ id: c.id, author: author(c), part: c.part, p: c.p, quote: c.quote, occurrence: c.occurrence });
  const input = {
    v: 1, replies: [], resolved: [],
    suggestions: take.filter((c) => c.replacement !== undefined).map((c) => ({ ...spot(c), replacement: c.replacement })),
    comments: take.map((c) => ({ ...spot(c), body: c.body })),
  };
  const problems = shapeProblems('applyInput', input);
  if (problems.length) throw fail(`the list of changes is not in the expected form: ${problems.slice(0, 3).join('; ')}`);
  const file = join(store.folder, 'apply.json');
  writeJson(file, input);
  // the review knows the file it started from, so the author can go back to it, and the comments that are in it already
  if (!state.file) readBack(store, open.word, open.paragraphs);
  const { result, out, record } = applyNext(store, open.word, file, 'suggest');
  for (const item of result.skipped) { const c = state.comments.get(item.id); missed.push({ what: c?.quote ?? item.id, why: `${item.what} not written: ${item.reason}`, ...(c?.replacement === undefined ? {} : { wanted: c.replacement }) }); }
  if (!result.wrote) return { word: shown(open.word), wrote: false, suggestions: 0, comments: 0, notApplied: missed, ...(warnings.length ? { warnings } : {}) };
  record((from) => markApplied(store, result, textsOf(dumpArticle(out)), from, texts));
  return { word: shown(out), wrote: true, suggestions: result.written.filter((item) => item.revisionIds.length).length, comments: result.written.length, notApplied: missed, ...(warnings.length ? { warnings } : {}) };
}

// ---------------------------------------------------------------- what a run saved

const runFolder = runFolderOf;
export type SavedEdit = { unitId: string; paragraphIndex: number; before: string; after: string; reason: string; matched: boolean; done?: boolean };
export const editsFile = (project: string, runId: string): string => join(runFolder(project, runId), 'synthesis-edits.json');
export function saveEdits(project: string, runId: string, edits: SavedEdit[]): string {
  const file = editsFile(project, runId);
  writeJson(file, { v: 1, edits });
  return file;
}

export type AuditNote = { unitId: string; paragraphIndex: number; paragraph: string; quote: string; body: string; category: string; severity: 'high' | 'medium'; done?: boolean };
const notesFile = (project: string, runId: string): string => join(runFolder(project, runId), 'audit-notes.json');

const TAG = /\s*\[NEEDS REVIEW(?:[^[\]]|\[[^\]]*\])*\]/gu;
/** The text without its "needs review" tags, and each tag with the place it stood. */
export function separateTags(text: string): { text: string; tags: { at: number; body: string }[] } {
  const tags: { at: number; body: string }[] = [];
  let removed = 0;
  const clean = text.replace(TAG, (tag: string, offset: number) => {
    tags.push({ at: offset - removed, body: tag.trim().slice(1, -1) });
    removed += tag.length;
    return '';
  });
  return { text: clean, tags };
}
/** The words a tag is about: the last words before it, never across a footnote mark. */
function quoteBefore(paragraph: string, at: number): string {
  const before = segmentsOf(paragraph.slice(0, at)).filter((part) => part.trim()).pop() ?? '';
  const words = /(?:\S+\s*){1,6}$/u.exec(before.trimEnd())?.[0].trim();
  return words ?? firstWords(segmentsOf(paragraph).find((part) => part.trim()) ?? paragraph);
}
function tagNotes(unitId: string, paragraphIndex: number, tagged: string): AuditNote[] {
  const { text, tags } = separateTags(tagged);
  return tags.map((tag) => ({ unitId, paragraphIndex, paragraph: text.trim(), quote: quoteBefore(text, tag.at), body: tag.body, category: /metadata|title|year|publisher|journal|volume/iu.test(tag.body) ? 'metadata-mismatch' : 'unverified', severity: 'medium' }));
}
type Verdict = { paragraphIndex: number; verdict: string; feedback: string; taggedText: string | null };
function verdictsOf(answer: unknown): Verdict[] {
  const results = (answer as { results?: unknown } | undefined)?.results;
  if (!Array.isArray(results)) throw fail('the auditor answer has no results list');
  return results.map((value) => {
    const row = value as Partial<Verdict>;
    if (!Number.isInteger(row.paragraphIndex) || !['PASS', 'FAIL', 'PARTIAL'].includes(String(row.verdict))) throw fail('a result of the auditor has no paragraphIndex or verdict');
    return { paragraphIndex: Number(row.paragraphIndex), verdict: String(row.verdict), feedback: String(row.feedback ?? ''), taggedText: typeof row.taggedText === 'string' ? row.taggedText : null };
  });
}
/** A paragraph without exactly one verdict was not checked: it is named, it gets a note, and it never counts as passed. */
function completed(paragraphs: string[], given: Verdict[]): { verdicts: Verdict[]; unanswered: number[] } {
  const unanswered = paragraphs.flatMap((_, index) => given.filter((row) => row.paragraphIndex === index).length === 1 ? [] : [index]);
  const missing = unanswered.map((paragraphIndex): Verdict => ({ paragraphIndex, verdict: 'PARTIAL', feedback: 'the citation check gave no clear verdict on this paragraph.', taggedText: null }));
  return { verdicts: [...given.filter((row) => !unanswered.includes(row.paragraphIndex)), ...missing], unanswered };
}
/** Notes of one auditor answer about `paragraphs`: the tags of passed paragraphs, the feedback of the others. */
function notesOf(unitId: string, paragraphs: string[], verdicts: Verdict[]): { notes: AuditNote[]; missed: Missed[] } {
  const notes: AuditNote[] = []; const missed: Missed[] = [];
  for (const row of verdicts) {
    const paragraph = paragraphs[row.paragraphIndex];
    if (paragraph === undefined) { missed.push({ what: `${unitId}, paragraph ${row.paragraphIndex}`, why: 'there is no such paragraph' }); continue; }
    if (row.verdict === 'PASS') {
      const tagged = row.taggedText ?? paragraph;
      // the auditor only adds tags: words it changed are not taken over
      if (same(separateTags(tagged).text) !== same(separateTags(paragraph).text)) missed.push({ what: `${unitId}, paragraph ${row.paragraphIndex}`, why: 'the auditor returned other words than the draft; only its notes were kept', wanted: tagged });
      notes.push(...tagNotes(unitId, row.paragraphIndex, tagged).map((note) => ({ ...note, paragraph: separateTags(paragraph).text.trim() })));
    } else {
      const clean = separateTags(paragraph).text.trim();
      notes.push({ unitId, paragraphIndex: row.paragraphIndex, paragraph: clean, quote: quoteBefore(clean, clean.length), body: `NEEDS REVIEW: ${row.feedback || 'the citation check did not pass this paragraph.'}`, category: 'unsupported-by-source', severity: row.verdict === 'FAIL' ? 'high' : 'medium' });
    }
  }
  return { notes, missed };
}
/** Replaces what is saved about these paragraphs of a unit (null: the whole unit) with the newest answer. */
function keepNotes(project: string, runId: string, unitId: string, indexes: Set<number> | null, notes: AuditNote[]): void {
  const file = notesFile(project, runId);
  const kept = readJson<{ notes: AuditNote[] }>(file, { notes: [] }).notes.filter((note) => note.unitId !== unitId || (indexes !== null && !indexes.has(note.paragraphIndex)));
  writeJson(file, { v: 1, notes: [...kept, ...notes] });
}

export function recordAudit(project: string, runId: string, unitId: string, answer: unknown): { unit: string; notes: number; notApplied: Missed[]; unanswered: number[] } {
  const draft = draftFileOf(project, unitId);
  if (!existsSync(draft)) throw fail(`there is no draft ${unitId}`);
  const paragraphs = paragraphsOf(readText(draft));
  const { verdicts, unanswered } = completed(paragraphs, verdictsOf(answer));
  const { notes, missed } = notesOf(unitId, paragraphs, verdicts);
  // the auditor gets a whole unit, so its answer is the whole truth about it: a redraft leaves no old notes
  keepNotes(project, runId, unitId, null, notes);
  return { unit: unitId, notes: notes.length, notApplied: missed, unanswered };
}

/** A tag that reached a draft anyway is moved to the notes before the Word file is made. */
export function separateDraftTags(project: string, runId: string, unitIds: string[]): number {
  let found = 0;
  for (const unitId of unitIds) {
    const draft = draftFileOf(project, unitId);
    if (!existsSync(draft)) continue;
    const raw = readText(draft);
    const { text, tags } = separateTags(raw);
    if (!tags.length) continue;
    paragraphsOf(raw).forEach((paragraph, index) => {
      const notes = tagNotes(unitId, index, paragraph);
      if (notes.length) keepNotes(project, runId, unitId, new Set([index]), notes);
      found += notes.length;
    });
    writeWork(draft, text);
  }
  return found;
}

// ---------------------------------------------------------------- a new Word file never takes a used name

/** The name `aw docx` may write: the asked one, or the next free one. A name is used when a Word file, a review
 * copy or a review of that name exists. */
export function freeWordName(project: string, out: string): string {
  const folder = dirname(out);
  const { stem, round } = splitName(out);
  const names = existsSync(folder) ? readdirSync(folder).filter((name) => /\.docx$/iu.test(name)).map(splitName) : [];
  const used = (name: string): boolean => names.some((other) => other.stem === name.normalize('NFC')) || existsSync(join(reviewFolder(project, resolve(folder, `${name}.docx`)), 'events.jsonl'));
  if (!round && !used(stem)) return out;
  let n = 2;
  while (used(`${stem}-${n}`)) n += 1;
  return join(folder, `${stem}-${n}.docx`);
}

// ---------------------------------------------------------------- finish: the first Word file

/** The paragraph of the Word file with these words, each one taken once. */
function paragraphWith(rows: Paragraph[], text: string, taken: Set<number> = new Set()): Paragraph | undefined {
  const wanted = same(text);
  return rows.find((row) => !taken.has(row.p) && same(row.text) === wanted);
}

function fromSynthesis(open: Open, edits: SavedEdit[], batch: Batch): void {
  const rows = bodyOf(open); const taken = new Set<number>();
  for (const edit of edits) {
    const [before, ...rest] = paragraphsOf(edit.before);
    const after = paragraphsOf(edit.after);
    const lost = (why: string): void => { batch.missed.push({ what: `${edit.unitId}, paragraph ${edit.paragraphIndex}: ${edit.reason}`, why, wanted: edit.after }); };
    if (!edit.matched) { lost('the edit did not match the draft'); continue; }
    if (!before || rest.length || after.length !== 1) { lost('the edit is not one paragraph'); continue; }
    const paragraph = paragraphWith(rows, unmarked(before), taken);
    if (!paragraph) { lost('the paragraph is not in the Word file as it was drafted'); continue; }
    taken.add(paragraph.p);
    if (markerIds(before).join() !== markerIds(after[0]!).join()) { lost('the edit adds, removes or moves a footnote mark'); continue; }
    const marks = open.marks.get(paragraph.p) ?? [];
    const changes = paragraphChanges(paragraph.text, marks, marks.length === markerIds(before).length ? alignMarks(segmentsOf(before), segmentsOf(after[0]!), marks) : segmentsOf(after[0]!));
    if (!changes) { lost('it cannot be shown as a suggestion beside a footnote mark'); continue; }
    propose(batch, paragraph, changes, { reviewer: 'editor', category: 'transition', severity: 'medium', body: edit.reason || 'A smoother transition.' });
  }
}

function fromNotes(open: Open, notes: AuditNote[], batch: Batch): void {
  for (const note of notes) {
    const paragraph = paragraphWith(bodyOf(open), unmarked(note.paragraph));
    if (!paragraph) { batch.missed.push({ what: `${note.unitId}, paragraph ${note.paragraphIndex}: ${note.body}`, why: 'the paragraph is not in the Word file as it was checked' }); continue; }
    const quote = paragraph.text.includes(note.quote) ? note.quote : firstWords(paragraph.text);
    remark(batch, paragraph, quote, { reviewer: 'citations', category: note.category, severity: note.severity, body: note.body });
  }
}

const FIXES: Record<string, [RegExp, string]> = {
  DOUBLE_COMMA: [/,[ ]?,/gu, ','],
  DOUBLE_PERIOD: [/(?<![.[(/])\.\.(?![.\])/])/gu, '.'],
  DOUBLE_SPACE: [/(?<=\S) {2,}(?=\S)/gu, ' '],
  NBSP_BEFORE_COLON: [/(?<=\S)[\u00a0\u202f]+(?=:)/gu, ''],
};
const SAY: Record<string, [string, string]> = {
  DOUBLE_COMMA: ['פסיק כפול', 'A doubled comma'],
  DOUBLE_PERIOD: ['נקודה כפולה', 'A doubled full stop'],
  DOUBLE_SPACE: ['רווח כפול', 'A doubled space'],
  NBSP_BEFORE_COLON: ['רווח לפני נקודתיים', 'A space before a colon'],
  UNBALANCED_BRACKET: ['סוגר שאין לו בן זוג', 'A bracket without its partner'],
  UNBALANCED_QUOTE: ['מירכאה שאין לה בת זוג', 'A quotation mark without its partner'],
  MIXED_QUOTE_CHARACTER: ['שני סוגי מירכאות יחד', 'Two kinds of quotation marks together'],
  GERSHAYIM_AS_QUOTE: ['גרשיים במקום מירכאות', 'An abbreviation mark used as a quotation mark'],
  MIRRORED_PARENTHESES: ['סוגריים הפוכים', 'Brackets in reverse order'],
  BIDI_MARK_LIKELY_MISSING: ['ייתכן שהסדר של אותיות לועזיות או ספרות ישתבש כאן', 'Latin letters or digits may show in the wrong order here'],
};
/** validate-hebrew-punctuation.py over the Word text: what code can fix is a suggestion, the rest a comment. */
function fromPunctuation(open: Open, folder: string, batch: Batch): void {
  const rows = bodyOf(open).filter((row) => row.text.trim() && !/quot|ציטוט|^BlockText$/iu.test(row.style));
  if (!rows.some((row) => HEBREW.test(row.text))) return;
  const file = join(folder, 'punctuation.md');
  writeWork(file, rows.map((row) => row.text.replace(/[\r\n]/gu, ' ')).join('\n\n'));
  const run = python('validate-hebrew-punctuation.py', [file]);
  if (run.status !== 0 && run.status !== 1) throw fail(run.stderr.trim() || 'the punctuation check could not run');
  const seen = new Set<string>();
  for (const match of run.stdout.matchAll(/:(\d+): ([A-Z_]+) /gu)) {
    const paragraph = rows[(Number(match[1]) - 1) / 2]; const code = match[2]!; const say = SAY[code];
    if (!paragraph || !say || seen.has(`${paragraph.p} ${code}`)) continue;
    seen.add(`${paragraph.p} ${code}`);
    const note: Note = { reviewer: 'editor', category: 'punctuation', severity: 'medium', body: say[HEBREW.test(paragraph.text) ? 0 : 1] };
    const rule = FIXES[code];
    if (!rule) { remark(batch, paragraph, firstWords(paragraph.text), note); continue; }
    const marks = open.marks.get(paragraph.p) ?? [];
    const borders = [0, ...marks, paragraph.text.length];
    const after = borders.slice(1).map((end, i) => paragraph.text.slice(borders[i], end).replace(rule[0], rule[1]));
    const changes = paragraphChanges(paragraph.text, marks, after);
    if (changes) propose(batch, paragraph, changes, note); else remark(batch, paragraph, firstWords(paragraph.text), note);
  }
}

type Fix = { quote: string; replacement: string; reason: string };
function fromFixes(open: Open, fixes: unknown, batch: Batch): void {
  if (!Array.isArray(fixes)) throw fail('--fixes must be a list of {"quote","replacement","reason"}');
  for (const value of fixes) {
    const fix = value as Partial<Fix>;
    if (typeof fix.quote !== 'string' || !fix.quote || typeof fix.replacement !== 'string' || typeof fix.reason !== 'string' || !fix.reason) throw fail('every fix needs a quote, a replacement and a reason');
    const holds = bodyOf(open).filter((row) => row.text.includes(fix.quote!));
    const lost = (why: string): void => { batch.missed.push({ what: fix.quote!, why, wanted: fix.replacement }); };
    const paragraph = holds[0];
    if (!paragraph || holds.length > 1 || paragraph.text.indexOf(fix.quote) !== paragraph.text.lastIndexOf(fix.quote)) { lost(paragraph ? 'these words appear more than once: quote more around them' : 'these words are not in the Word file'); continue; }
    const start = paragraph.text.indexOf(fix.quote);
    const changes = changesBetween(fix.quote, fix.replacement)?.map((change) => ({ ...change, start: change.start + start, end: change.end + start }));
    if (!changes || changes.some((change) => (open.marks.get(paragraph.p) ?? []).some((mark) => mark > change.start && mark < change.end))) { lost('it cannot be shown as a suggestion beside a footnote mark'); continue; }
    propose(batch, paragraph, changes, { reviewer: 'editor', category: 'wording', severity: 'medium', body: fix.reason });
  }
}

export function finish(store: Store, runId: string, fixes?: unknown): Written {
  const open = openWord(store);
  const batch: Batch = { comments: [], missed: [] };
  const edits = readJson<{ edits: SavedEdit[] }>(editsFile(store.project, runId), { edits: [] }).edits;
  const notes = readJson<{ notes: AuditNote[] }>(notesFile(store.project, runId), { notes: [] }).notes;
  fromSynthesis(open, edits.filter((edit) => !edit.done), batch);
  fromNotes(open, notes.filter((note) => !note.done), batch);
  fromPunctuation(open, runFolder(store.project, runId), batch);
  if (fixes !== undefined) fromFixes(open, fixes, batch);
  const result = write(store, open, batch);
  // saved once it is in the store: running finish again proposes nothing twice
  if (edits.length) saveEdits(store.project, runId, edits.map((edit) => ({ ...edit, done: true })));
  if (notes.length) writeJson(notesFile(store.project, runId), { v: 1, notes: notes.map((note) => ({ ...note, done: true })) });
  if (result.notApplied.length) writeJson(join(runFolder(store.project, runId), 'not-applied.json'), result.notApplied);
  return result;
}

// ---------------------------------------------------------------- text and compare: the edit phases

type Row = { p: number; text: string };
/** Writes the file the caller named, which stays in the project and is no link. */
function writeOut(project: string, path: string, text: string): void {
  if (isWork(path)) { writeWork(path, text); return; }
  if (lstatSync(path, { throwIfNoEntry: false })?.isSymbolicLink()) throw fail(`${basename(path)} is a link to another file, so nothing was written`);
  inProject(project, path, 'suggest');
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text, 'utf8');
}
/** Writes the current Word text, footnote marks as [^w1] with their notes below, for `aw edit`. */
export function extractText(store: Store, out: string, pick: { section?: string; range?: string } = {}): { word: string | null; paragraphs: number } {
  if (!wordFileOf(store)) return { word: null, paragraphs: 0 };
  const open = openWord(store);
  let rows = bodyOf(open).filter((row) => row.text.trim());
  if (pick.section) {
    const at = rows.findIndex((row) => row.heading !== null && same(row.text) === same(pick.section!));
    if (at < 0) throw fail(`there is no heading "${pick.section}". The headings are: ${rows.filter((row) => row.heading !== null).map((row) => row.text).join(' | ') || 'none (use --range)'}`);
    const end = rows.findIndex((row, i) => i > at && row.heading !== null && row.heading <= rows[at]!.heading!);
    rows = rows.slice(at + 1, end < 0 ? rows.length : end);
  }
  if (pick.range) {
    const [from, to] = pick.range.split('-').map(Number);
    if (!Number.isInteger(from) || !Number.isInteger(to)) throw fail('--range is two paragraph numbers, such as 3-6');
    rows = rows.filter((row) => row.p >= from! && row.p <= to!);
  }
  let n = 0; const definitions: string[] = [];
  const marked = rows.map((row) => {
    const marks = open.marks.get(row.p) ?? []; const notes = open.notes.get(row.p) ?? [];
    let text = ''; let last = 0;
    marks.forEach((mark, i) => {
      n += 1;
      const part = notes[i]; // a picture has a mark too, and no note
      const note = part ? open.paragraphs.filter((item) => item.part === part).map((item) => item.text.trim()).join(' ') : '';
      if (note) definitions.push(`[^w${n}]: ${note}`);
      text += `${row.text.slice(last, mark)}[^w${n}]`; last = mark;
    });
    // an empty line would read as the end of the paragraph
    return (text + row.text.slice(last)).replace(BREAKS, '\n');
  });
  writeOut(store.project, out, `${[...marked, ...(definitions.length ? [definitions.join('\n')] : [])].join('\n\n')}\n`);
  writeOut(store.project, `${out}.map.json`, `${JSON.stringify({ v: 1, rows: rows.map((row): Row => ({ p: row.p, text: row.text })) }, null, 2)}\n`);
  return { word: slashed(relative(store.project, open.word)), paragraphs: rows.length };
}

/** Which old and new paragraphs are untouched, and the stretches between them that are not. */
function regions(old: string[], now: string[]): { a: number[]; b: number[] }[] {
  const x = old.map(same); const y = now.map(same);
  const lcs = Array.from({ length: x.length + 1 }, () => new Uint32Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i -= 1) for (let j = y.length - 1; j >= 0; j -= 1) lcs[i]![j] = x[i] === y[j] ? lcs[i + 1]![j + 1]! + 1 : Math.max(lcs[i + 1]![j]!, lcs[i]![j + 1]!);
  const out: { a: number[]; b: number[] }[] = [];
  let i = 0; let j = 0; let open: { a: number[]; b: number[] } | null = null;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) { open = null; i += 1; j += 1; continue; }
    if (!open) { open = { a: [], b: [] }; out.push(open); }
    if (j >= y.length || (i < x.length && lcs[i + 1]![j]! >= lcs[i]![j + 1]!)) open.a.push(i++); else open.b.push(j++);
  }
  return out;
}

export function compare(store: Store, options: { old: string; now: string; instruction: string; audit?: unknown }): Written {
  const map = readJson<{ rows: Row[] } | null>(`${options.old}.map.json`, null);
  if (!map) throw fail('--old must be a file that "aw suggest text" wrote');
  const open = openWord(store);
  const oldRaw = readText(options.old); const newRaw = readText(options.now);
  const old = paragraphsOf(oldRaw); const now = paragraphsOf(newRaw);
  if (old.length !== map.rows.length) throw fail('the --old file was changed: run "aw suggest text" again');
  const batch: Batch = { comments: [], missed: [] };
  const audit = options.audit === undefined ? [] : completed(now, verdictsOf(options.audit)).verdicts;
  const { notes, missed } = notesOf('edit', now, audit);
  batch.missed.push(...missed);
  const failed = new Set(audit.filter((row) => row.verdict === 'FAIL').map((row) => row.paragraphIndex));
  const note: Note = { reviewer: 'editor', category: 'requested-edit', severity: 'medium', body: options.instruction.trim() };
  const hebrew = HEBREW.test(old.join(' '));
  const taken = new Set<number>();
  const rows = bodyOf(open);
  /** The Word paragraph an old paragraph came from, if its words are still there. */
  const inWord = old.map((_, i): Paragraph | undefined => {
    const row = map.rows[i]!;
    const at = rows.find((item) => item.p === row.p && item.text === row.text) ?? paragraphWith(rows, row.text, taken);
    if (at) taken.add(at.p);
    return at;
  });
  // where each new paragraph lands, for the auditor's notes about it
  const landed = new Map<number, Paragraph>();
  const equalAt = (): void => {
    let i = 0;
    now.forEach((text, j) => {
      const found = old.findIndex((before, k) => k >= i && same(before) === same(text));
      if (found >= 0) { if (inWord[found]) landed.set(j, inWord[found]!); i = found + 1; }
    });
  };
  equalAt();
  for (const region of regions(old, now)) {
    const lost = (why: string, wanted: string): void => { batch.missed.push({ what: region.a.map((i) => firstWords(old[i]!)).join(' / ') || 'a new paragraph', why, wanted }); };
    const wanted = region.b.map((j) => now[j]!).join('\n\n');
    if (region.a.some((i) => !inWord[i])) { lost('the passage changed in the Word file since its text was taken', wanted); continue; }
    if (region.a.length !== region.b.length && region.b.length) {
      // suggestions cannot add or join paragraphs: the new wording is shown in a comment
      const anchor = region.a.length ? inWord[region.a[0]!] : inWord.filter((_, i) => same(old[i]!) === same(now[region.b[0]! - 1] ?? ''))[0] ?? inWord.find(Boolean);
      if (anchor) remark(batch, anchor, firstWords(anchor.text), { ...note, body: `${note.body}\n${hebrew ? 'נוסח מוצע (שינוי בחלוקה לפסקאות)' : 'Proposed wording (the paragraphs change)'}:\n${unmarked(wanted)}` });
      lost('paragraphs cannot be added or joined by a suggestion: the wording is in a comment', wanted);
      continue;
    }
    region.a.forEach((i, at) => {
      const paragraph = inWord[i]!; const j = region.b[at];
      const text = j === undefined ? '' : now[j]!;
      if (j !== undefined) landed.set(j, paragraph);
      if (j !== undefined && failed.has(j)) { batch.missed.push({ what: firstWords(paragraph.text), why: 'the citation check did not pass the new wording, so it is not suggested', wanted: text }); return; }
      const marks = open.marks.get(paragraph.p) ?? [];
      const sameMarks = j === undefined || markerIds(old[i]!).join() === markerIds(text).join();
      const changes = sameMarks ? paragraphChanges(paragraph.text, marks, j === undefined ? marks.map(() => '').concat('') : segmentsOf(text)) : null;
      if (!changes) {
        batch.missed.push({ what: firstWords(paragraph.text), why: 'a footnote mark was added, removed or moved, or words stand only beside one', wanted: text });
        remark(batch, paragraph, firstWords(paragraph.text), { ...note, body: `${note.body}\n${hebrew ? 'נוסח מוצע' : 'Proposed wording'}: ${unmarked(text)}` });
        return;
      }
      propose(batch, paragraph, changes, note);
    });
  }
  const given = definitionsOf(oldRaw).join('\n');
  if (definitionsOf(newRaw).some((line) => !given.includes(line))) batch.missed.push({ what: 'footnotes', why: 'the text of a footnote changed; a suggestion cannot change a note', wanted: definitionsOf(newRaw).join('\n') });
  for (const item of notes) {
    const paragraph = landed.get(item.paragraphIndex) ?? paragraphWith(rows, unmarked(item.paragraph));
    if (!paragraph) { batch.missed.push({ what: item.body, why: 'the paragraph is not in the Word file' }); continue; }
    const quote = paragraph.text.includes(item.quote) ? item.quote : firstWords(paragraph.text);
    remark(batch, paragraph, quote, { reviewer: 'citations', category: item.category, severity: item.severity, body: item.body });
  }
  return write(store, open, batch, true);
}

// ---------------------------------------------------------------- command line

const USAGE = `expected aw suggest <command>, one of:
  finish   --article <file.docx> --run <id> [--fixes <json>] [--take current|given]
  audit    --run <id> --unit <unitId> --results <auditor answer>
  text     --article <file> --out <file> [--section <heading> | --range <from>-<to>] [--take current|given]
  compare  --article <file> --old <text file> --new <file> --instruction-file <file> [--audit <auditor answer>]`;

/** Exit codes: 0 done, 2 a bad call or nothing could be done, 3 the Word file is open. */
export function runSuggestCli(args: string[]): number {
  const value = (name: string): string | undefined => {
    const at = args.indexOf(name);
    if (at < 0) return undefined;
    const next = args[at + 1];
    if (!next || next.startsWith('--')) throw fail(`${name} needs a value\n${USAGE}`);
    return next;
  };
  const need = (name: string): string => { const got = value(name); if (!got) throw fail(`${name} is required\n${USAGE}`); return got; };
  try {
    const command = args[0] ?? '';
    if (!['finish', 'audit', 'text', 'compare'].includes(command)) throw fail(USAGE);
    const project = projectDir();
    const at = (name: string): string => resolve(project, need(name));
    const store = (): Store => openStore(project, at('--article'));
    const answer = (name: string): unknown => {
      const parsed = parseAnswer(readText(at(name)));
      if (parsed === undefined) throw fail(`${need(name)} is not the auditor's JSON answer`);
      return parsed;
    };
    const take = value('--take');
    if (take !== undefined && take !== 'current' && take !== 'given') throw fail('--take must be current or given');
    /** The article goes on from the file the author chose, or the question which one that is. */
    const settled = (work: (store: Store) => object): object | WordChoice => { const one = store(); return settleWord(one, take as Take | undefined, 'suggest') ?? work(one); };
    let result: object;
    if (command === 'audit') result = recordAudit(project, need('--run'), need('--unit'), answer('--results'));
    else if (command === 'finish') result = settled((one) => finish(one, need('--run'), value('--fixes') ? JSON.parse(readText(at('--fixes'))) as unknown : undefined));
    else if (command === 'text') result = settled((one) => extractText(one, at('--out'), { section: value('--section'), range: value('--range') }));
    else result = compare(store(), { old: at('--old'), now: at('--new'), instruction: readText(at('--instruction-file')), ...(value('--audit') ? { audit: answer('--audit') } : {}) });
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
    return 0;
  } catch (error) {
    const message = error instanceof Error ? error.message : 'ERROR suggest: unknown failure';
    process.stderr.write(`${message}\n`);
    return message.includes('is open in Word') ? 3 : 2;
  }
}
