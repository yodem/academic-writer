// Writing the next Word copy so that a stop at any moment leaves nothing half done. Before docx_review.py writes, what is
// about to be written is noted in `writes/` of the review folder; the script adds its result just before the new file gets
// its name; the note goes away once the store has recorded the file. A note whose command is gone is finished, or dropped
// when there is no file, by the next command that opens the article.
import { randomUUID } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs';
import { hostname } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { alive, fileRef, loadState, nextReviewFile, readEvents, recordRevision, requireCurrent, sameFile, shapeProblems, splitName, textsOf, MovedOn, type ApplyResult, type FileRef, type Outcome, type ReadResult, type Store } from './comments.ts';
import { inProject } from './paths.ts';
import { dumpArticle, inReview, python, writeJson } from './review-run.ts';

/** What a revise round adds to the note, so that the round can be recorded too. */
export type Round = { run: string; outcomes: Outcome[] };
type Note = { v: 1; pid: number; host: string; out: string; from: FileRef; round?: Round };
type Last = { run: string; outcomes: Outcome[]; word: string };

const folderOf = (store: Store): string => join(store.folder, 'writes');
const lastFile = (store: Store): string => join(folderOf(store), 'last.json');
const resultOf = (note: string): string => note.replace(/\.json$/u, '.result');
const drop = (note: string): void => { for (const path of [note, resultOf(note), `${resultOf(note)}.tmp`]) rmSync(inReview(path), { force: true }); };
/** Notes of this process whose file is being written now. */
const atWork = new Set<string>();
function readJson(path: string): unknown { try { return JSON.parse(readFileSync(path, 'utf8')) as unknown; } catch { return undefined; } }

export type Next = {
  result: ApplyResult; out: string;
  /** Records the file in the store with `work`. When the article went on from another file meanwhile, the new file is taken away again. */
  record: <T>(work: (from: FileRef) => T) => T;
  /** Takes the new file away again. */
  discard: () => void;
};
/** Writes the changes in `input` into the next review copy of `word`, which must be the current file of the review. */
export function applyNext(store: Store, word: string, input: string, command: string, round?: Round): Next {
  requireCurrent(store, word, command);
  const out = nextReviewFile(store.project, resolve(store.project, store.article), loadState(store).file);
  inProject(store.project, dirname(out), command);
  const from = fileRef(store, word);
  const file = join(folderOf(store), `${randomUUID()}.json`);
  const note: Note = { v: 1, pid: process.pid, host: hostname(), out: basename(out), from, ...(round ? { round } : {}) };
  writeJson(file, note);
  atWork.add(file);
  const run = python('docx_review.py', ['apply', word, input, out, '--record', resultOf(file)]);
  let result: ApplyResult | undefined;
  try { result = JSON.parse(run.stdout) as ApplyResult; } catch { result = undefined; }
  // a script that was stopped says nothing, and may have finished the file: then the note stays
  if (result) { if (run.status !== 0 || !result.wrote) drop(file); }
  if (run.status !== 0 || !result?.wrote) atWork.delete(file);
  if (run.status !== 0 || !result) throw new Error(`ERROR ${command}: ${result?.error ?? (run.stderr.trim() || 'the Word file could not be written')}`);
  const discard = (): void => { if (result.wrote) rmSync(out, { force: true }); drop(file); atWork.delete(file); };
  return {
    result, out, discard,
    record: (work) => {
      try {
        const value = work(from);
        drop(file);
        return value;
      } catch (error) {
        if (error instanceof MovedOn) discard(); // any other problem leaves the note, and the next command records the file
        throw error;
      } finally { atWork.delete(file); }
    },
  };
}

/** Whether the file is the one that was written, even when the author has worked in it since. */
function carries(store: Store, path: string, result: ApplyResult): boolean {
  if (fileRef(store, path).sha256 === result.sha256) return true;
  const run = python('docx_review.py', ['read', path]);
  if (run.status !== 0) return false;
  const { threads } = JSON.parse(run.stdout) as ReadResult;
  const there = threads.flatMap((thread) => [thread, ...thread.replies]);
  const upper = (id: string | null): string | undefined => id?.toUpperCase();
  return result.written.some((item) => [...(item.body === undefined ? [] : [item.paraId]), ...item.replies.map((reply) => reply.paraId)]
    .some((paraId) => there.some((one) => (paraId !== null && upper(one.paraId) === upper(paraId)) || (one.author === item.author && one.date === item.date))));
}

function finishOne(store: Store, path: string): void {
  if (atWork.has(path)) return;
  const note = readJson(path) as Partial<Note> | undefined;
  if (note?.host === hostname() ? note.pid !== process.pid && alive(Number(note.pid)) : note?.host !== undefined && Date.now() - statSync(path).mtimeMs < thresholds.review.lockStaleMs) return; // still at work
  const result = readJson(resultOf(path)) as ApplyResult | undefined;
  const out = join(dirname(resolve(store.project, store.article)), basename(String(note?.out)));
  if (!note?.from || !result?.wrote || shapeProblems('applyResult', result).length || !existsSync(out) || splitName(out).stem !== splitName(store.article).stem) { drop(path); return; }
  const file = { ...fileRef(store, out), sha256: String(result.sha256) };
  const recorded = readEvents(store.folder).events.some((event) => event.type === 'marked' && sameFile(event.file, file));
  if (!recorded) {
    // the name was taken and the writing stopped there
    if (statSync(out).size === 0) { rmSync(out); drop(path); return; }
    // the article went on without that file, or it is another file: it stays, and `strayCopies` names it
    if (!sameFile(loadState(store).file, note.from) || !carries(store, out, result)) { drop(path); return; }
    const untouched = fileRef(store, out).sha256 === file.sha256;
    const source = resolve(store.project, note.from.path);
    const was = untouched && existsSync(source) && fileRef(store, source).sha256 === note.from.sha256 ? textsOf(dumpArticle(source)) : undefined;
    recordRevision(store, note.round?.outcomes ?? [], undefined, result, untouched ? textsOf(dumpArticle(out)) : undefined, { from: note.from, file, ...(was ? { was } : {}) });
  }
  if (note.round) writeJson(lastFile(store), { ...note.round, word: file.path } satisfies Last);
  drop(path);
}
/** Finishes or drops what an earlier command left when it was stopped. */
export function finishWrites(store: Store): void {
  const folder = folderOf(store);
  if (!existsSync(folder)) return;
  for (const name of readdirSync(folder).filter((item) => /^[0-9a-f-]{36}\.json$/u.test(item))) {
    try { finishOne(store, join(folder, name)); } catch { /* the note stays for the next command */ }
  }
}
/** The revise round that was recorded although its command was stopped before it could say so. */
export function finishedRound(store: Store, run: string): Last | undefined {
  const last = existsSync(lastFile(store)) ? readJson(lastFile(store)) as Last | undefined : undefined;
  return last?.run === run && Array.isArray(last.outcomes) ? last : undefined;
}

/** Review copies later than the current one that the store knows nothing about: nothing in them is read. */
export function strayCopies(store: Store): string[] {
  const { file } = loadState(store);
  const folder = dirname(resolve(store.project, store.article));
  if (!file || !existsSync(folder)) return [];
  const known = new Set(readEvents(store.folder).events.flatMap((event) => event.type === 'marked' || event.type === 'file' || event.type === 'returned' ? [basename(event.file.path)] : []));
  const { stem } = splitName(store.article);
  return readdirSync(folder).map((name) => name.normalize('NFC')).filter((name) => /^[^~.].*\.docx$/iu.test(name) && splitName(name).stem === stem && splitName(name).round > file.round && !known.has(name))
    .map((name) => `There is a later copy, ${name}, that this review has no record of, so nothing in it was read. The article here is ${file.path}. If your work is in ${name}, name that file and run this again.`);
}
