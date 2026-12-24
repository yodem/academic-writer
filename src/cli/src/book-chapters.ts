// The chapters of a book, for `aw book` and `aw revise`: one Word file split at its top headings, or a folder of
// chapter files. A chapter is known by its text and its title, never by its number, so moving one keeps its comments
// and notes. What was saved about the book is in `book/book.json`, in the review folder of the file or of the folder.
// Chapter texts and titles are the author's data: they stay in that folder and never go to activity events.
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, renameSync, statSync } from 'node:fs';
import { basename, join, relative, resolve } from 'node:path';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { changesOffered, hashText, loadState, markFile, openStore, reviewFolder, splitName, type Store } from './comments.ts';
import { LANGUAGE, RUN_ID, SUBSTANCE, currentWord, dumpArticle, dumpFile, dumpLines, hebrewShare, inReview, readText, refuseOpen, remove, writeJson, writeText, type RoundName } from './review-run.ts';
import { inProject } from './paths.ts';
import type { Paragraph } from './review.ts';

const settings = thresholds.review;
export const fail = (reason: string): Error => new Error(`ERROR book: ${reason}`);

/** What is kept about a chapter. `hash` is its text when last seen; `read` the text each reviewer last read; `notes.made` the text its notes were made from
 * and `notes.seen` the same chapter now, when only our own suggestions changed it. All are names of files in `texts/`. */
export type Saved = { id: string; title: string; stem?: string; hash: string; read: Record<string, string>; notes?: { made: string; seen: string }; out?: true };
/** `current` is the step whose agents are out: waiting for their answers, or collected. */
export type Run = {
  id: string; round: RoundName; geminiOnly: boolean; ended: boolean; stopped?: string;
  current?: { step: 'chapter' | 'notes' | 'compare'; ids: string[]; collected: boolean; checks: number };
  tried: string[]; notesTried: string[]; compareTried: boolean; toBuild: string[];
  scores: Record<string, string>; built: Record<string, { word: string; inWord: number; report: string; notRun: { reviewer: string; why: string }[] }>;
};
export type Book = { v: 1; level?: number; ordered: boolean; chapters: Saved[]; comparison?: { key: string; ids: string[] }; run?: Run };
/** Where a book is: `folder` its review folder, `dir` the place for what belongs to the whole book. */
export type BookAt = { project: string; path: string; kind: 'file' | 'folder'; folder: string; dir: string };
/** A chapter as it stands now. `rows` are its paragraphs that hold text, its notes last; `all` is the whole Word file. */
export type Chapter = Saved & { n: number; words: number; rows: Paragraph[]; all: Paragraph[]; store: Store; word: string; created: boolean; warning?: string };
export type Look = { chapters: Chapter[]; /** Words before the first chapter that are not read. */ opening: number; level?: number; added: Chapter[]; gone: Saved[]; moved: boolean };

export function bookAt(project: string, given: string): BookAt {
  const path = resolve(project, given);
  if (!existsSync(path)) throw fail(`there is no file or folder ${given}`);
  inProject(project, path, 'book');
  const kind = statSync(path).isDirectory() ? 'folder' : 'file';
  if (kind === 'file' && !/\.(docx|md|markdown)$/iu.test(path)) throw fail('--book must be a Word file (.docx), a .md file, or a folder with one file for each chapter');
  const folder = kind === 'file' ? openStore(project, path).folder : reviewFolder(project, `${path}.book`);
  return { project, path, kind, folder, dir: join(folder, 'book') };
}
const bookFile = (dir: string): string => join(dir, 'book.json');

const CHAPTER = /^ch-[0-9a-f]{8}$/u; const HASH = /^[0-9a-f]{64}$/u; const COMMENT = /^c-[0-9a-f]{12}$/u;
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const fits = (pattern: RegExp) => (value: unknown): value is string => typeof value === 'string' && pattern.test(value);
const listOf = (value: unknown, one: (item: unknown) => boolean): boolean => Array.isArray(value) && value.every(one);
const tableOf = (value: unknown, key: (name: string) => boolean, one: (item: unknown) => boolean): boolean => isRecord(value) && Object.entries(value).every(([name, item]) => key(name) && one(item));
const isText = (value: unknown): value is string => typeof value === 'string';
const isFlag = (value: unknown): boolean => typeof value === 'boolean';
/** A name of a chapter file in the folder itself, so that it can lead nowhere else. */
const isStem = (value: unknown): boolean => isText(value) && value !== '' && value !== '.' && value !== '..' && !/[\\/\0]/u.test(value);
function isSaved(value: unknown): boolean {
  return isRecord(value) && fits(CHAPTER)(value.id) && isText(value.title) && fits(HASH)(value.hash) && (value.stem === undefined || isStem(value.stem))
    && tableOf(value.read, (name) => ([...SUBSTANCE, ...LANGUAGE] as string[]).includes(name), fits(HASH)) && (value.out === undefined || value.out === true)
    && (value.notes === undefined || (isRecord(value.notes) && fits(HASH)(value.notes.made) && fits(HASH)(value.notes.seen)));
}
function isRun(value: unknown): boolean {
  const known = (id: unknown): boolean => fits(CHAPTER)(id) || id === 'comparison';
  const step = (now: unknown): boolean => isRecord(now) && ['chapter', 'notes', 'compare'].includes(String(now.step)) && listOf(now.ids, fits(CHAPTER)) && (now.ids as unknown[]).length > 0 && isFlag(now.collected) && Number.isInteger(now.checks);
  return isRecord(value) && fits(RUN_ID)(value.id) && ['substance', 'language', 'all'].includes(String(value.round)) && isFlag(value.geminiOnly) && isFlag(value.ended) && isFlag(value.compareTried)
    && (value.stopped === undefined || isText(value.stopped)) && (value.current === undefined || step(value.current))
    && listOf(value.tried, fits(CHAPTER)) && listOf(value.notesTried, fits(CHAPTER)) && listOf(value.toBuild, known) && tableOf(value.scores, fits(CHAPTER), isText)
    && tableOf(value.built, (id) => id === '' || CHAPTER.test(id), (item) => isRecord(item) && isText(item.word) && Number.isInteger(item.inWord) && isText(item.report)
      && listOf(item.notRun, (one) => isRecord(one) && isText(one.reviewer) && isText(one.why)));
}
function isBook(value: unknown): value is Book {
  return isRecord(value) && value.v === 1 && isFlag(value.ordered) && (value.level === undefined || (Number.isInteger(value.level) && Number(value.level) >= 1 && Number(value.level) <= 9))
    && listOf(value.chapters, isSaved) && new Set((value.chapters as Saved[]).map((chapter) => chapter.id)).size === (value.chapters as Saved[]).length
    && (value.comparison === undefined || (isRecord(value.comparison) && (value.comparison.key === '' || fits(HASH)(value.comparison.key)) && listOf(value.comparison.ids, fits(COMMENT))))
    && (value.run === undefined || isRun(value.run));
}
/** What was saved about the book. Its ids and hashes become names of files, so a record that is not exactly ours is refused. */
export function loadBook(dir: string): Book | undefined {
  const file = bookFile(dir);
  if (!existsSync(file)) return undefined;
  let value: unknown;
  try { value = JSON.parse(readText(file)); } catch { value = undefined; }
  if (!isBook(value)) throw fail(`the record of this book is damaged or was changed by hand: ${file}. Move that file away and start again. The comments and the Word files stay as they are.`);
  return value;
}
/** Written beside and then renamed, so a stop in the middle leaves the old record whole. */
export function saveBook(at: BookAt, book: Book): void {
  const file = bookFile(at.dir);
  writeJson(`${file}.new`, book);
  renameSync(`${file}.new`, inReview(file));
}

// ---------------------------------------------------------------- the text of a chapter

const textOf = (rows: Paragraph[]): string[] => rows.map((row) => row.text.normalize('NFC'));
export const hashOf = (rows: Paragraph[]): string => hashText(JSON.stringify(textOf(rows)));
/** Keeps the text a reviewer or a reader worked on, under its hash, and returns the hash. */
export function keepText(dir: string, rows: Paragraph[]): string {
  const hash = hashOf(rows); const file = join(dir, 'texts', `${hash}.json`);
  if (!existsSync(file)) writeJson(file, textOf(rows));
  return hash;
}
type Change = { quote: string; replacement: string };
/** True when `now` is `was` with some of these changes made or taken back: what a paragraph looks like after our suggestions were written, accepted or rejected. */
export function onlyOurs(was: string, now: string, changes: Change[]): boolean {
  if (was === now) return true;
  const pairs = changes.flatMap(({ quote, replacement }) => [[quote, replacement], [replacement, quote]].map((pair) => pair.map((text) => text!.normalize('NFC')) as [string, string]))
    .filter(([from, to]) => from !== to && was.includes(from) && now.includes(to));
  const seen = new Set<string>();
  const from = (i: number, j: number): boolean => {
    if (seen.has(`${i},${j}`)) return false;
    seen.add(`${i},${j}`);
    let same = 0;
    while (i + same < was.length && was[i + same] === now[j + same]) same += 1;
    if (i + same === was.length && j + same === now.length) return true;
    for (let at = same; at >= 0; at -= 1) for (const [old, made] of pairs) if (was.startsWith(old, i + at) && now.startsWith(made, j + at) && from(i + at + old.length, j + at + made.length)) return true;
    return false;
  };
  return from(0, 0);
}
/** True when the chapter still has the text kept under `hash`, but for changes the plugin offered. */
export function sameText(dir: string, hash: string | undefined, chapter: { rows: Paragraph[]; hash: string }, changes: () => Change[]): boolean {
  if (hash === undefined) return false;
  if (hash === chapter.hash) return true;
  const file = join(dir, 'texts', `${hash}.json`);
  if (!existsSync(file)) return false;
  const was = JSON.parse(readFileSync(file, 'utf8')) as string[]; const now = textOf(chapter.rows);
  return was.length === now.length && was.every((text, i) => onlyOurs(text, now[i]!, text === now[i] ? [] : changes()));
}

// ---------------------------------------------------------------- where the chapters are

/** The paragraphs of a Word file, read again only when the file changed: every command looks at every chapter, and a book has many. */
function dumpOnce(at: BookAt, word: string, used: Set<string>): Paragraph[] {
  const name = `${createHash('sha256').update(readFileSync(word)).digest('hex')}.jsonl`;
  used.add(name);
  const kept = join(at.dir, 'dumps', name);
  if (existsSync(kept)) { try { return dumpFile(kept); } catch { /* cut off while it was written */ } }
  const all = dumpArticle(word);
  writeText(kept, dumpLines(all));
  return all;
}

const wordsIn = (rows: Paragraph[]): number => rows.reduce((sum, row) => sum + (row.text.match(/\S+/gu)?.length ?? 0), 0);
/** The paragraphs with text of one stretch of the body, and then the notes marked in them. */
function stretch(all: Paragraph[], from: number, to: number): Paragraph[] {
  const body = all.filter((row) => row.part === 'body' && row.p >= from && row.p < to && row.text.trim());
  const marks = new Set(body.flatMap((row) => row.notes ?? []));
  return [...body, ...all.filter((row) => marks.has(row.part) && row.text.trim())];
}
const HOW = 'Open the file in Word, give the title of every chapter the style "Heading 1" (the Styles list on the Home tab), save it and run this again. Or put every chapter in a file of its own, all in one folder, and give the folder.';
type Found = Pick<Chapter, 'title' | 'rows' | 'all' | 'store' | 'word' | 'created' | 'warning' | 'hash'> & { stem?: string };

/** What stands before the first chapter, and the title it is read under when it is long enough to be read as a chapter of its own. */
function openingOf(all: Paragraph[], first: number): { rows: Paragraph[]; words: number; title?: string } {
  const rows = stretch(all, 0, first); const words = wordsIn(rows);
  if (words < settings.bookOpeningWords) return { rows, words };
  return { rows, words, title: hebrewShare(rows.map((row) => row.text).join('\n')) ? 'לפני הפרק הראשון' : 'Before the first chapter' };
}

/** One Word file: a chapter starts at every heading of the top level, the first level that has more than one heading (a book's own title stands alone above it). */
function chaptersOfFile(at: BookAt, level: number | undefined, used: Set<string>): { found: Found[]; opening: number; level?: number } {
  const store = openStore(at.project, at.path);
  const word = currentWord(store);
  refuseOpen(word.path, 'book');
  const all = dumpOnce(at, word.path, used);
  const headings = all.filter((row) => row.part === 'body' && row.heading !== null && row.text.trim() && !/^toc/iu.test(row.style));
  const top = level ?? [1, 2, 3, 4, 5, 6, 7, 8, 9].find((n) => headings.filter((row) => row.heading === n).length > 1);
  const starts = headings.filter((row) => row.heading === top);
  if (!starts.length) throw fail(headings.length ? `${basename(word.path)} has headings, but not ones that divide it into chapters. ${HOW}` : `${basename(word.path)} has no headings, so there is no telling where a chapter starts. ${HOW}`);
  const end = Number.MAX_SAFE_INTEGER;
  const found = starts.map((row, i): Found => { const rows = stretch(all, row.p, starts[i + 1]?.p ?? end); return { title: row.text.trim(), rows, all, store, word: word.path, created: word.created, warning: word.warning, hash: hashOf(rows) }; });
  const { rows: before, words, title } = openingOf(all, starts[0]!.p);
  if (title === undefined) return { found, opening: words, level: top };
  return { found: [{ title, rows: before, all, store, word: word.path, created: word.created, warning: word.warning, hash: hashOf(before) }, ...found], opening: 0, level: top };
}

/** A folder: every Word or Markdown file is a chapter, in the natural order of the names (2 before 10). A draft, its Word file and its review copies are one. */
function chaptersOfFolder(at: BookAt, used: Set<string>): Found[] {
  const names = readdirSync(at.path, { withFileTypes: true }).filter((entry) => entry.isFile() && /\.(docx|md|markdown)$/iu.test(entry.name) && !/^[~.]/u.test(entry.name)).map((entry) => entry.name);
  const files = new Map<string, string[]>();
  for (const name of names) { const { stem } = splitName(name); files.set(stem, [...(files.get(stem) ?? []), name]); }
  if (!files.size) throw fail(`the folder ${basename(at.path)} holds no Word (.docx) or .md files. Put one file for each chapter in it.`);
  const stems = [...files.keys()].sort((a, b) => a.localeCompare(b, 'he', { numeric: true }));
  return stems.map((stem): Found => {
    // the latest Word file, or the draft when there is none
    const best = [...files.get(stem)!].sort((a, b) => Number(/\.docx$/iu.test(b)) - Number(/\.docx$/iu.test(a)) || splitName(b).round - splitName(a).round)[0]!;
    const store = openStore(at.project, join(at.path, best));
    const word = currentWord(store, true);
    refuseOpen(word.path, 'book');
    const all = dumpOnce(at, word.path, used); const rows = stretch(all, 0, Number.MAX_SAFE_INTEGER);
    const heading = rows.find((row) => row.heading !== null || /^title$/iu.test(row.style));
    return { title: heading?.text.trim() ?? stem, stem, rows, all, store, word: word.path, created: word.created, warning: word.warning, hash: hashOf(rows) };
  });
}

/** The chapters as they stand now, each with what was saved about it. Found again by its text first, then by its file, its title, and its text without the title. */
export function look(at: BookAt, book: Book | undefined, level = book?.level): Look {
  const used = new Set<string>();
  const { found, opening, level: top } = at.kind === 'file' ? chaptersOfFile(at, level, used) : { found: chaptersOfFolder(at, used), opening: 0, level: undefined };
  // a Word file that changed leaves the reading of its old text behind: only the readings of the chapters as they are now are kept
  const dumps = join(at.dir, 'dumps');
  for (const name of existsSync(dumps) ? readdirSync(dumps) : []) if (!used.has(name)) remove(join(dumps, name));
  const saved = book?.chapters ?? [];
  const pairs = new Map<Found, Saved>(); const taken = new Set<Saved>();
  const bare = (rows: string[]): string => JSON.stringify(rows.slice(1));
  const kept = (was: Saved): string[] => { const file = join(at.dir, 'texts', `${was.hash}.json`); return existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) as string[] : []; };
  const rules: ((now: Found, was: Saved) => boolean)[] = [
    (now, was) => now.hash === was.hash,
    (now, was) => sameText(at.dir, was.hash, now, offered(was.stem === undefined ? now.store : openStore(at.project, join(at.path, `${was.stem}.docx`)))),
    (now, was) => now.stem !== undefined && now.stem === was.stem,
    (now, was) => now.title === was.title,
    (now, was) => now.rows.length > 1 && bare(textOf(now.rows)) === bare(kept(was)),
  ];
  for (const rule of rules) for (const now of found) {
    if (pairs.has(now)) continue;
    const was = saved.find((one) => !taken.has(one) && rule(now, one));
    if (was) { pairs.set(now, was); taken.add(was); }
  }
  const ids = new Set(saved.map((one) => one.id));
  const chapters = found.map((now): Chapter => {
    const was = pairs.get(now);
    let id = was?.id ?? '';
    for (let cut = 0; !id || (!was && ids.has(id)); cut += 1) id = `ch-${hashText(`${now.hash}${cut}`).slice(0, 8)}`;
    ids.add(id);
    return { read: {}, ...(was ?? {}), ...now, id, n: 0, words: wordsIn(now.rows) };
  });
  // an order the author gave for the files stays; a new file goes to its end
  const place = (chapter: Chapter): number => { const i = saved.findIndex((one) => one.id === chapter.id); return i < 0 ? saved.length : i; };
  if (at.kind === 'folder' && book?.ordered) chapters.sort((a, b) => place(a) - place(b));
  chapters.filter((chapter) => !chapter.out).forEach((chapter, i) => { chapter.n = i + 1; });
  const known = chapters.filter((chapter) => saved.some((one) => one.id === chapter.id)).map((chapter) => chapter.id);
  const gone = saved.filter((one) => !taken.has(one));
  const before = saved.filter((one) => taken.has(one)).map((one) => one.id);
  return { chapters, opening, ...(top === undefined ? {} : { level: top }), gone, added: chapters.filter((chapter) => !known.includes(chapter.id)), moved: known.some((id, i) => id !== before[i]) };
}
/** The changes offered in a store, read once and only when a text differs. */
export function offered(store: Store): () => Change[] {
  let changes: Change[] | undefined;
  return () => changes ??= changesOffered(store);
}

/** What is saved of a chapter as it stands now. */
export function toSaved({ id, title, stem, rows, read, notes, out }: Chapter, dir: string): Saved {
  return { id, title, ...(stem === undefined ? {} : { stem }), hash: keepText(dir, rows), read, ...(notes ? { notes } : {}), ...(out ? { out } : {}) };
}

/** The comments of a chapter file are kept under the name of the file. When the author renamed files to move chapters, the comments go with the text. True when any moved. */
export function moveStores(at: BookAt, book: Book, chapters: Chapter[]): boolean {
  const folderOf = (stem: string): string => openStore(at.project, join(at.path, `${stem}.docx`)).folder;
  const moves = chapters.flatMap((chapter) => {
    const was = book.chapters.find((one) => one.id === chapter.id)?.stem;
    return was === undefined || chapter.stem === undefined || was === chapter.stem || !existsSync(folderOf(was)) ? [] : [{ from: folderOf(was), to: chapter.store.folder, chapter }];
  });
  // out of the way first, since two chapters may have changed places
  for (const { from, to } of moves) { inReview(from); inReview(to); }
  for (const { from } of moves) renameSync(from, `${from}.moving`);
  for (const { from, to, chapter } of moves) {
    if (existsSync(to)) renameSync(to, `${to}.old-${Date.now()}`);
    renameSync(`${from}.moving`, to);
    const files = readdirSync(at.path).filter((name) => /\.docx$/iu.test(name) && splitName(name).stem === chapter.stem).sort((a, b) => splitName(b).round - splitName(a).round);
    if (files[0] && loadState(chapter.store).file) markFile(chapter.store, join(at.path, files[0]));
  }
  return moves.length > 0;
}

// ---------------------------------------------------------------- for revise

export type ChapterRows = { id: string; title: string; rows: Paragraph[] };
/** The confirmed chapters of a book in one Word file, in this text of it; undefined when the article is no book. */
export function chaptersIn(store: Store, all: Paragraph[]): ChapterRows[] | undefined {
  const book = loadBook(join(store.folder, 'book'));
  if (!book || book.chapters.some((chapter) => chapter.stem !== undefined)) return undefined;
  const top = book.level;
  const starts = all.filter((row) => row.part === 'body' && row.heading === top && row.text.trim() && !/^toc/iu.test(row.style));
  const opening = starts[0] && openingOf(all, starts[0].p);
  const before = opening?.title === undefined ? [] : [{ id: 'at-start', title: opening.title, rows: opening.rows }];
  return [...before, ...starts.map((row, i) => ({ id: `at-${row.p}`, title: row.text.trim(), rows: stretch(all, row.p, starts[i + 1]?.p ?? Number.MAX_SAFE_INTEGER) }))];
}
/** The paragraphs around these places, enough to judge a remark on two of them without reading the book, and every heading. */
export function around(all: Paragraph[], places: { part: string; p: number | null }[]): Paragraph[] {
  const filled = all.filter((row) => row.text.trim());
  const wide = settings.bookContextParagraphs;
  const keep = new Set<Paragraph>(filled.filter((row) => row.heading !== null));
  for (const place of places) {
    // a note is read where its mark stands
    const at = filled.findIndex((row) => place.part === 'body' ? row.part === 'body' && row.p === place.p : row.notes?.includes(place.part));
    if (at < 0) continue;
    for (const row of filled.slice(Math.max(0, at - wide), at + wide + 1)) if (row.part === 'body') keep.add(row);
  }
  const marks = new Set([...keep].flatMap((row) => row.notes ?? []));
  return filled.filter((row) => keep.has(row) || marks.has(row.part));
}
export const shown = (project: string, path: string): string => relative(project, path).replace(/\\/gu, '/');
