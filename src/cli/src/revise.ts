// `aw revise`: the article's comments and tracked changes, answered.
// prepare | check | audit | build are the mechanical half of `/academic-writer:write revise`: they read the Word file and the
// store, write what the responder and the auditor read, check their answers and write the next Word file. The phase only starts
// the agents and asks the author. classify | apply route what the author said about their style, terms or the plugin.
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createHash, randomBytes } from 'node:crypto';
import { basename, dirname, join, relative, resolve } from 'node:path';
import { callGemini } from './gemini.ts';
import { Budget } from './ledger.ts';
import { dataDir, inProject, isInside, projectDir, realPath } from './paths.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { appendVoicePair, voiceFromBook, writeVoiceStyleWords } from './voice.ts';
import { emit, endRunOnError, startRunOnce } from './activity.ts';
import { checkPlan, decisionOf, fileRef, loadState, openStore, pending, recordRevision, requireCurrent, requireSameFile, returnTo, shapeProblems, splitName, textsOf, threadGone, toAudit, wordsOf, type ApplyResult, type Outcome, type Problem, type ReadResult, type ReviewState, type Store, type StoredComment, type Texts, type ToAudit } from './comments.ts';
import { applyNext, finishedRound, strayCopies, type Next } from './writes.ts';
import { DISPLAY, auditBatch, auditPrompt, citationCategory, dumpArticle, dumpFile, dumpLines, hebrewShare, issuesOf, ownFile, parseAnswer, python, quotedIn, readText, refuseOpen, remove, sourcesFile, sync, whichWord, writeJson, writeText, type Take, type WordChoice } from './review-run.ts';
import { around, chaptersIn, type ChapterRows } from './book-chapters.ts';
import type { Paragraph } from './review.ts';

export type ReviseCategory = 'text_edit' | 'argument' | 'voice_signal' | 'plugin_defect';
/** `author` is who wrote the comment. `confirmed` is set by the phase on an item the author said yes to. */
export type ReviseItem = { id: string; category: ReviseCategory; proposal: Record<string, unknown>; author?: string; confirmed?: boolean };
export type RevisePlan = { runId: string; pluginVersion: string; items: ReviseItem[] };
type Confirm = (group: ReviseItem[]) => Promise<boolean>;
let dataOverride: string | undefined;
let confirm: Confirm = async () => false;
export function __setDataDir(value: string): void { dataOverride = value; }
export function __confirm(value: Confirm): void { confirm = value; }
function voiceDir(): string { return dataOverride ?? join(dataDir(), 'voice'); }
function append(file: string, row: unknown): void { mkdirSync(dirname(file), { recursive: true }); appendFileSync(file, `${JSON.stringify(row)}\n`, 'utf8'); }

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
/** `input` is what docx-read-review.py prints, `{items, summary}`, or the list of items alone. */
export async function classify(input: unknown, runId: string): Promise<{ items: ReviseItem[] }> {
  const items: unknown = isRecord(input) ? input.items : input;
  if (!Array.isArray(items)) throw new Error('ERROR revise.classify: expected the reader\'s {items, summary} or a list of items');
  return endRunOnError(runId, 'revise', () => classifyItems(items, runId));
}
async function classifyItems(items: unknown[], runId: string): Promise<{ items: ReviseItem[] }> {
  startRunOnce(runId, 'revise');
  emit(runId, 'revise', 'step_start', { step: 'read' });
  const schema = { type: 'OBJECT', properties: { items: { type: 'ARRAY', items: { type: 'OBJECT', properties: { id: { type: 'STRING' }, category: { type: 'STRING', enum: ['text_edit','argument','voice_signal','plugin_defect'] }, proposal: { type: 'OBJECT' } }, required: ['id','category','proposal'] } } }, required: ['items'] };
  const fallback = async (): Promise<string> => {
    const caps = (thresholds.budget as Record<string, { maxTokens: number; maxUsd: number }>).revise;
    const result = await callGemini({ step: 'revise.classify', system: 'Classify review feedback accurately. Return JSON only.', parts: [JSON.stringify(items)], responseSchema: schema, runId, budget: new Budget(runId, caps) });
    return JSON.stringify(result.json);
  };
  const parsed: unknown = JSON.parse(await fallback());
  if (typeof parsed !== 'object' || parsed === null || !Array.isArray((parsed as {items?: unknown}).items)) throw new Error('ERROR revise.classify: missing verdict');
  emit(runId, 'revise', 'step_end', { step: 'read' });
  // the model gives back ids only; who wrote each comment is taken from the file, never from the model
  const authors = new Map(items.filter(isRecord).map((item) => [String(item.id), item.author]));
  return { items: (parsed as { items: ReviseItem[] }).items.map((item) => { const author = authors.get(item.id); return typeof author === 'string' ? { ...item, author } : item; }) };
}

/** Makes one text edit, or says why it was not made. */
function applyTextEdit(item: ReviseItem): string | undefined {
  const { file, before, after } = item.proposal;
  if (typeof file !== 'string' || typeof before !== 'string' || typeof after !== 'string' || !before) return 'it does not say which file to change, or what to change into what';
  const target = resolve(projectDir(), file);
  if (!isInside(realPath(projectDir()), target)) return 'the file is outside this project';
  const body = readFileSync(target, 'utf8');
  if (!body.includes(before)) throw new Error(`ERROR revise.apply: anchor not found for ${item.id}`);
  if (body.indexOf(before) !== body.lastIndexOf(before)) return 'the words to change appear more than once in the file';
  writeFileSync(target, body.replace(before, () => after), 'utf8');
  return undefined;
}

export type Applied = { applied: string[]; deferred: string[]; notMade: { id: string; reason: string }[] };
export async function applyPlan(plan: RevisePlan): Promise<Applied> {
  return endRunOnError(plan.runId, 'revise', () => applyItems(plan));
}
async function applyItems(plan: RevisePlan): Promise<Applied> {
  if (!dataOverride) dataDir();
  const applied: string[] = []; const deferred: string[] = []; const notMade: Applied['notMade'] = [];
  const feedbackDir = join(dataOverride ?? dataDir(), 'feedback');
  startRunOnce(plan.runId, 'revise');
  emit(plan.runId, 'revise', 'step_start', { step: 'update-draft' });
  for (const item of plan.items) {
    append(join(dataOverride ?? dataDir(), 'labels', 'revise.classify.jsonl'), { point: 'revise.classify', itemId: item.id, label: item.category });
    if (typeof item.proposal.changeId === 'string' && (item.proposal.label === 'uphold' || item.proposal.label === 'refute')) {
      append(join(dataOverride ?? dataDir(), 'labels', 'proofread.verify.jsonl'), { point: 'proofread.verify', changeId: item.proposal.changeId, label: item.proposal.label });
    }
    if (item.category === 'text_edit') {
      const reason = applyTextEdit(item);
      if (reason === undefined) applied.push(item.id); else { deferred.push(item.id); notMade.push({ id: item.id, reason }); }
    }
    else if (item.category === 'argument') {
      const file = join(projectDir(), '.academic-helper', 'revise-todo.md');
      mkdirSync(join(projectDir(), '.academic-helper'), { recursive: true });
      appendFileSync(file, `\n- [ ] ${item.author ? `${item.author}: ` : ''}${String(item.proposal.text ?? JSON.stringify(item.proposal))}\n`, 'utf8'); deferred.push(item.id);
    } else if (item.category === 'plugin_defect') {
      append(join(feedbackDir, 'ledger.jsonl'), { ts: new Date().toISOString(), runId: plan.runId, step: String(item.proposal.step ?? 'unknown'), item: item.proposal, authorWords: String(item.proposal.authorWords ?? ''), ...(item.author ? { author: item.author } : {}), pluginVersion: plan.pluginVersion }); applied.push(item.id);
    } else {
      const accepted = item.confirmed === true || await confirm([item]);
      if (!accepted) { deferred.push(item.id); continue; }
      const dir = voiceDir(); mkdirSync(dir, { recursive: true });
      const { before, after } = item.proposal;
      if (before || after) appendVoicePair({ before: String(before ?? ''), after: String(after ?? ''), source: plan.runId }, dataOverride ?? dataDir());
      const wordsInBook = item.proposal.styleWords !== undefined && voiceFromBook(dataOverride ?? dataDir());
      if (item.proposal.styleWords !== undefined && !wordsInBook) writeVoiceStyleWords(item.proposal.styleWords, dataOverride ?? dataDir());
      if (item.proposal.terms !== undefined) writeFileSync(join(projectDir(), '.academic-helper', 'terms.json'), JSON.stringify(item.proposal.terms, null, 2), 'utf8');
      if (wordsInBook) notMade.push({ id: item.id, reason: 'the style words live on the page "Voice · Words" of the voice book in Trove; give this to the trove:book-writer agent: ' + JSON.stringify(item.proposal.styleWords) });
      if (wordsInBook && !before && !after && item.proposal.terms === undefined) deferred.push(item.id); else applied.push(item.id);
    }
  }
  emit(plan.runId, 'revise', 'step_end', { step: 'update-draft' });
  emit(plan.runId, 'revise', 'step_start', { step: 'update-stores' });
  emit(plan.runId, 'revise', 'step_end', { step: 'update-stores' });
  emit(plan.runId, 'revise', 'run_end', { exit: 'OK' });
  return { applied, deferred, notMade };
}

// ---------------------------------------------------------------- the article's comments: prepare

type Who = { agent: string; prompt: string; answer: string };
/** Paragraphs as they would read with a suggestion, sent to the auditor under a number of their own. */
type Audited = { n: number; key: string; ids: string[]; text: string };
/** `revise/revise.json` in the review folder: one round, from the reading of the Word file to the new one. */
type Revision = {
  v: 1; run: string; /** The Word file that was read, and its hash. Kept as a name, checked when it is read back. */ word: string; sha256: string; dump: string; asked: string[]; atLimit: string[]; outcomes: Outcome[]; problems: Problem[];
  checked: boolean; audits: (Who & { entries: Audited[] })[]; audited: boolean;
  /** Keys of the proposed paragraphs that passed the auditor, and the suggestions that need the check while the article has no source list. */
  passed: string[]; unchecked: string[];
  /** What the author left out at the last build, and how many times paragraphs were sent to the auditor. */
  leftOut: string[]; auditRound: number;
  /** The comments whose answers are awaited, and where those answers go; `settled` are the outcomes of the group before them, and `later` the
   * comments on two chapters of a book, which are asked about after all the others. */
  asking: string[]; answers: string[]; later: string[]; settled: Outcome[]; book: boolean;
  done?: { word: string; counts: Record<string, number>; message: string };
};

const fail = (reason: string): Error => new Error(`ERROR revise: ${reason}`);
const folderOf = (store: Store): string => join(store.folder, 'revise');
const fileOf = (store: Store): string => join(folderOf(store), 'revise.json');
const answerFile = (store: Store, name: string): string => join(folderOf(store), 'answers', `${name}.txt`);
/** A run name of revise is made by the program or given with `--run`. */
const REVISE_RUN = /^(?!\.)[\w.-]{1,80}$/u;
const RESPONDER_ANSWER = /^responder(?:-(?:\d\d|last))?$/u;
const AUDIT_ANSWER = /^audit-\d+-\d\d$/u;
/** The auditor of one batch: every path and the prompt follow from the name of the batch. */
function auditorFor(store: Store, run: string, name: string): Who {
  return { agent: 'academic-writer:auditor', prompt: auditPrompt(store.project, run, `revise-${name}`, join(folderOf(store), `${name}.txt`)), answer: answerFile(store, name) };
}
/** A saved round as this program would have made it: names and comment ids are checked, and every path and prompt is made again from the review folder. */
function readRevision(store: Store, raw: unknown): Revision | undefined {
  if (!isRecord(raw) || raw.v !== 1 || typeof raw.run !== 'string' || !REVISE_RUN.test(raw.run) || typeof raw.sha256 !== 'string') return undefined;
  const ids = (value: unknown): value is string[] => Array.isArray(value) && value.every((id) => typeof id === 'string' && /^c-[0-9a-f]{12}$/u.test(id));
  if (![raw.asked, raw.atLimit, raw.unchecked, raw.leftOut, raw.asking, raw.later].every(ids)) return undefined;
  if (![raw.outcomes, raw.problems, raw.passed, raw.settled].every(Array.isArray)) return undefined;
  const { answers, audits, done } = raw;
  if (!Array.isArray(answers) || !answers.every((name) => typeof name === 'string' && RESPONDER_ANSWER.test(name))) return undefined;
  if (!Array.isArray(audits) || !audits.every((audit) => isRecord(audit) && typeof audit.name === 'string' && AUDIT_ANSWER.test(audit.name) && Array.isArray(audit.entries))) return undefined;
  if (done !== undefined && !(isRecord(done) && typeof done.word === 'string' && isInside(realPath(store.project), resolve(store.project, done.word)))) return undefined;
  const run = raw.run; const word = ownFile(store, raw.file);
  if (word === undefined) return undefined;
  return {
    ...(raw as unknown as Revision), word, dump: join(folderOf(store), 'article.jsonl'),
    answers: (answers as string[]).map((name) => answerFile(store, name)),
    audits: (audits as { name: string; entries: Audited[] }[]).map(({ name, entries }) => ({ ...auditorFor(store, run, name), entries })),
  };
}
function need(store: Store): Revision {
  if (!existsSync(fileOf(store))) throw fail('nothing was prepared for this article: run "aw revise prepare" first');
  let raw: unknown;
  try { raw = JSON.parse(readText(fileOf(store))); } catch { raw = undefined; }
  const revision = readRevision(store, raw);
  if (!revision) throw fail(`the record of this round is damaged or was changed by hand: ${fileOf(store)}. Run "aw revise prepare" again. The comments and the Word files stay as they are.`);
  return revision;
}
const named = (path: string): string => basename(path, '.txt');
/** What is kept of a round: no path and no prompt. */
function save(store: Store, revision: Revision): void {
  const { word, dump: _dump, answers, audits, ...kept } = revision;
  writeJson(fileOf(store), { ...kept, file: basename(word), answers: answers.map(named), audits: audits.map(({ answer, entries }) => ({ name: named(answer), entries })) });
}
const shown = (store: Store, path: string): string => relative(store.project, path).replace(/\\/gu, '/');

/** The Word file to read. When the author named another file than the one the review recorded, that is the author's choice, never ours. */
function wordFile(store: Store, take: Take | undefined): string | WordChoice {
  const article = resolve(store.project, store.article);
  const named = /\.docx$/iu.test(article);
  if (named && !existsSync(article)) throw fail(`there is no file ${shown(store, article)}`);
  const recorded = whichWord(store, take, 'revise', true);
  if (recorded !== undefined) return recorded;
  const word = named ? article : join(dirname(article), `${splitName(article).stem}.docx`);
  if (!existsSync(word)) throw fail(`${shown(store, article)} has no Word file yet. Run /academic-writer:write review first, or name the Word file that holds your comments.`);
  return word;
}

/** What the responder reads of a comment. */
function forResponder(c: StoredComment): object {
  return {
    id: c.id, reviewer: c.reviewer, ...(c.author ? { author: c.author } : {}), kind: c.kind, category: c.category, severity: c.severity, part: c.part, p: c.p, quote: c.quote, occurrence: c.occurrence,
    ...(!c.quote && wordsOf(c) ? { lostQuote: wordsOf(c), note: 'The words in lostQuote are no longer in the text. p is the paragraph they stood in, when that is still known.' } : {}),
    body: c.body, ...(c.replacement === undefined ? {} : { replacement: c.replacement }),
    ...(c.secondQuote ? { secondQuote: { part: c.secondQuote.part, p: c.secondQuote.p, quote: c.secondQuote.quote, ...(c.secondQuote.file ? { file: c.secondQuote.file } : {}) } } : {}),
    replies: c.replies.map(({ author, own, body }) => ({ author, own, body })),
  };
}
const responderPrompt = (dump: string, comments: string, rules: string, rejections: string): string => [
  `The article: ${dump}`, `The open comments: ${comments}`, ...(existsSync(rules) ? [`The author's voice rules: ${rules}`] : []), ...(existsSync(rejections) ? [`Earlier rejections: ${rejections}`] : []),
].join('\n');
const paths = (store: Store): { comments: string; rules: string; rejections: string } => ({ comments: join(folderOf(store), 'comments.json'), rules: join(folderOf(store), 'voice-rules.md'), rejections: join(folderOf(store), 'rejections.json') });
/** One more group of comments for a responder, with files of its own. */
function responderFor(store: Store, name: string, dump: string, list: StoredComment[]): Who {
  const { rules, rejections } = paths(store);
  const comments = join(folderOf(store), `comments-${name}.json`);
  writeJson(comments, list.map(forResponder));
  return { agent: 'academic-writer:comment-responder', prompt: responderPrompt(dump, comments, rules, rejections), answer: answerFile(store, `responder-${name}`) };
}
/** The comments of a book in the order they are answered: each chapter by itself, then those that speak of two chapters or stand outside every chapter. */
function inChapters(asked: StoredComment[], chapters: ChapterRows[]): { groups: { rows: Paragraph[]; list: StoredComment[] }[]; last: StoredComment[] } {
  const holds = (chapter: ChapterRows, place: { part: string; p: number | null; file?: string }): boolean => place.file === undefined && chapter.rows.some((row) => row.part === place.part && row.p === place.p);
  const groups = chapters.map((chapter) => ({ rows: chapter.rows, list: asked.filter((c) => holds(chapter, c) && (!c.secondQuote || holds(chapter, c.secondQuote))) })).filter((group) => group.list.length);
  const placed = new Set(groups.flatMap((group) => group.list));
  return { groups, last: asked.filter((c) => !placed.has(c)) };
}
/** The other chapter as it stands now: the file the comment names, or, when the author renamed the chapter files since, the one beside it that holds the words. */
function otherChapter(store: Store, file: string, quotes: string[]): Paragraph[] | undefined {
  const folder = dirname(file);
  if (!isInside(realPath(store.project), folder)) return undefined;
  const stems = [...new Set([splitName(file).stem, ...(existsSync(folder) ? readdirSync(folder) : []).filter((name) => /^[^~.].*\.docx$/iu.test(name)).map((name) => splitName(name).stem)])];
  let named: Paragraph[] | undefined;
  for (const stem of stems) {
    const word = [loadState(openStore(store.project, join(folder, `${stem}.docx`))).file?.path, join(folder, `${stem}.docx`)].flatMap((path) => path === undefined ? [] : [resolve(store.project, path)]).find((path) => existsSync(path));
    if (!word) continue;
    const rows = dumpArticle(inProject(store.project, word, 'revise'));
    if (quotes.every((quote) => rows.some((row) => row.text.includes(quote)))) return rows;
    if (stem === splitName(file).stem) named = rows;
  }
  return named;
}
/** The responder for remarks on two chapters: it sees both places, and the edits made for the other comments, which it must not touch. */
function lastResponder(store: Store, revision: Revision, state: ReviewState, paragraphs: Paragraph[], whole: boolean): Who {
  const list = revision.later.flatMap((id) => state.comments.get(id) ?? []);
  const dump = join(folderOf(store), 'two-chapters.jsonl');
  writeText(dump, dumpLines(whole ? paragraphs : around(paragraphs, list.flatMap((c) => [c, ...(c.secondQuote && c.secondQuote.file === undefined ? [c.secondQuote] : [])]))));
  const who = responderFor(store, 'last', dump, list);
  const lines = betweenChapters(store, list, whole);
  if (revision.settled.some((outcome) => outcome.edits?.length)) {
    const stay = join(folderOf(store), 'edits-that-stay.json');
    writeJson(stay, revision.settled.flatMap((outcome) => outcome.edits ?? []).map(({ part, p, quote, replacement }) => ({ part, p, quote, replacement })));
    lines.push(`The edits of the other comments, which stay and must not be overlapped: ${stay}`);
  }
  Object.assign(revision, { asking: revision.later, later: [], answers: [who.answer], problems: [] });
  return { ...who, prompt: `${who.prompt}\n${lines.join('\n')}` };
}
/** What a responder is told about remarks on two chapters, with the other chapter's text in a file of its own. */
function betweenChapters(store: Store, list: StoredComment[], whole: boolean): string[] {
  const lines = ['The article is one or more chapters of a book. Some of these comments speak of two chapters: look at both places before you answer.'];
  if (!whole) lines.push('The article file holds the headings of the book and the passages around the places, not every chapter whole.');
  [...new Set(list.flatMap((c) => c.secondQuote?.file ?? []))].forEach((file, i) => {
    const other = otherChapter(store, resolve(store.project, file), list.flatMap((c) => c.secondQuote?.file === file ? [c.secondQuote.quote] : []));
    if (!other) return;
    const text = join(folderOf(store), `other-${i + 1}.jsonl`);
    writeText(text, dumpLines(other));
    lines.push(`The other chapter, where secondQuote.file is ${file}: ${text}`);
  });
  if (lines.some((line) => line.startsWith('The other chapter'))) lines.push('Edits can be made only in the article file. When the other chapter is the one to change, ask the author, with the exact words to change there.');
  return lines;
}
const LANGUAGE = ['hebrew', 'grammar', 'proofread', 'editor'];
const said = (c: StoredComment): boolean => c.reviewer === 'author' || c.replies.some((reply) => !reply.own);

export function prepareRevision(store: Store, options: { run?: string; take?: Take } = {}): object {
  if (options.run !== undefined && !REVISE_RUN.test(options.run)) throw fail('the name given with --run can hold only letters without accents, digits, ".", "_" and "-", up to 80 of them, and cannot start with a full stop');
  const word = wordFile(store, options.take);
  if (typeof word !== 'string') return word;
  inProject(store.project, word, 'revise');
  refuseOpen(word, 'revise');
  if (options.take === 'given' && fileRef(store, word).path !== loadState(store).file?.path) returnTo(store, word);
  const before = loadState(store);
  const folder = folderOf(store);
  remove(folder);
  const { paragraphs, read } = sync(store, word, folder, 'revise');
  const state = loadState(store);
  const run = options.run ?? `revise-${new Date().toISOString().replace(/[-:]/gu, '').replace('T', '-').slice(0, 15)}-${randomBytes(2).toString('hex')}`;
  startRunOnce(run, 'revise', store.project);
  emit(run, 'revise', 'step_start', { step: 'read' }, store.project);

  // the others are only in the report. One whose thread went away with its text is here too, when the author still waits for an answer.
  const open = pending(state).filter((c) => c.wordId !== undefined);
  const asked = open.filter((c) => c.rounds < thresholds.review.reviseRounds);
  const atLimit = open.filter((c) => c.rounds >= thresholds.review.reviseRounds);
  const dump = join(folder, 'article.jsonl');
  const { comments, rules, rejections } = paths(store);
  writeText(dump, dumpLines(paragraphs));
  writeJson(comments, asked.map(forResponder));
  const voice = join(dataDir(), 'voice', 'rules.md');
  if (existsSync(voice)) writeText(rules, readText(voice));
  if (state.rejected.length) writeJson(rejections, state.rejected.map(({ part, p, quote, replacement }) => ({ part, p, quote, replacement })));
  const revision: Revision = {
    v: 1, run, word: shown(store, word), sha256: read.sha256, dump, asked: asked.map((c) => c.id), atLimit: atLimit.map((c) => c.id), outcomes: [], problems: [], checked: !asked.length, audits: [], audited: false, passed: [], unchecked: [], leftOut: [], auditRound: 0,
    asking: asked.map((c) => c.id), answers: [answerFile(store, 'responder')], later: [], settled: [], book: false,
  };
  const responders = asked.length ? chapterResponders(store, revision, state, asked, paragraphs) : undefined;
  save(store, revision);
  if (!asked.length) emit(run, 'revise', 'step_end', { step: 'read' }, store.project);

  const known = new Set(before.comments.keys());
  const decided = [...state.decided].filter((id) => !before.decided.has(id)).map((id) => decisionOf(state, id));
  const count = (name: string): number => decided.filter((item) => item === name).length;
  // what the author wrote, for the question whether some of it is about their style or about the plugin
  const words = [
    ...asked.filter(said).flatMap((c) => [...(c.reviewer === 'author' ? [{ what: 'comment', quote: wordsOf(c), text: c.body }] : []), ...c.replies.filter((reply) => !reply.own).map((reply) => ({ what: 'reply', quote: wordsOf(c), text: reply.body }))]),
    ...state.rejected.slice(before.rejected.length).map((edit) => ({ what: 'rejection', quote: edit.quote, suggested: edit.replacement })),
  ];
  const wordsFile = join(folder, 'author-said.json');
  if (words.length) writeJson(wordsFile, words);
  const ours = !before.file && read.threads.some((thread) => /\((?:Claude|Gemini|automatic check)\)$/u.test(thread.author));
  const warnings = [...(read.warnings ?? []), ...strayCopies(store), ...(ours ? ['This file holds comments of our reviewers, but no review is recorded under its name. If you renamed or moved it, give it back its old name and place and start again; otherwise those comments are read as if you wrote them.'] : [])];
  return {
    run, word: revision.word,
    read: { newComments: [...state.comments.values()].filter((c) => c.reviewer === 'author' && !known.has(c.id)).length, accepted: count('accepted'), rejected: count('rejected'), partly: count('mixed'), changedByHand: count('changed') },
    open: { total: asked.length, yours: asked.filter((c) => c.reviewer === 'author').length, argument: asked.filter((c) => c.reviewer !== 'author' && !LANGUAGE.includes(c.reviewer)).length, wording: asked.filter((c) => LANGUAGE.includes(c.reviewer)).length },
    afterTheLastRound: atLimit.length, lostTheirPlace: [...state.comments.values()].filter((c) => c.status === 'orphaned').length,
    onlyInTheReport: pending(state).length - open.length, warnings,
    ...(words.length ? { authorSaid: wordsFile } : {}),
    ...(responders && responders.length > 1 ? { responders } : {}),
    responder: responders ? responders.length > 1 ? null : responders[0] : asked.length ? { agent: 'academic-writer:comment-responder', prompt: responderPrompt(dump, comments, rules, rejections), answer: answerFile(store, 'responder') } : null,
  };
}

/** For a book: one responder for each chapter that has open comments, or, when only remarks on two chapters are open, the one for those. Undefined for an article. */
function chapterResponders(store: Store, revision: Revision, state: ReviewState, asked: StoredComment[], paragraphs: Paragraph[]): Who[] | undefined {
  const chapters = chaptersIn(store, paragraphs);
  if (!chapters && !asked.some((c) => c.secondQuote?.file !== undefined)) return undefined;
  const { groups, last } = chapters ? inChapters(asked, chapters)
    : { groups: [{ rows: paragraphs, list: asked.filter((c) => c.secondQuote?.file === undefined) }].filter((group) => group.list.length), last: asked.filter((c) => c.secondQuote?.file !== undefined) };
  Object.assign(revision, { book: chapters !== undefined, later: last.map((c) => c.id) });
  if (!groups.length) return [lastResponder(store, revision, state, paragraphs, !chapters)];
  const responders = groups.map(({ rows, list }, i) => {
    const name = String(i + 1).padStart(2, '0');
    const dump = join(folderOf(store), `chapter-${name}.jsonl`);
    writeText(dump, dumpLines(rows));
    return responderFor(store, name, dump, list);
  });
  Object.assign(revision, { asking: groups.flatMap((group) => group.list.map((c) => c.id)), answers: responders.map((who) => who.answer) });
  return responders;
}
/** The answers of several responders as one; undefined when none can be read. */
function answersOf(files: string[]): unknown {
  const read = files.map((path) => existsSync(path) ? parseAnswer(readText(path)) : undefined);
  if (read.length === 1) return read[0];
  const lists = read.flatMap((answer) => isRecord(answer) && Array.isArray(answer.outcomes) ? [answer.outcomes as unknown[]] : []);
  return lists.length ? { outcomes: lists.flat() } : undefined;
}

// ---------------------------------------------------------------- check: the responder's answer

const PLAIN: Record<string, [hebrew: string, english: string]> = {
  'rejected-before': ['כל הצעה שעלתה כאן חוזרת על שינוי שכבר נדחה. מה הנוסח הרצוי?', 'Every change that came up here repeats one you already rejected. What wording would you like?'],
  'inside-quotation': ['השינוי שעלה כאן נוגע במילים של ציטוט, ולכן לא נרשם. האם יש לתקן את הציטוט לפי המקור?', 'The change that came up here touches the words of a quotation, so it was not made. Should the quotation be corrected from its source?'],
  'note-edit': ['השינוי נמצא בתוך הערת שוליים, ושם אי אפשר לרשום הצעה. מה הנוסח הרצוי להערה?', 'The change is inside a note, where a suggestion cannot be written. What should the note say?'],
  other: ['לא נמצא כאן תיקון שאפשר לרשום בבטחה. מה הנוסח הרצוי, או מה חסר?', 'No change could be written here safely. What wording would you like, or what is missing?'],
};
const question = (id: string, reply: string): Outcome => ({ id, outcome: 'ask-author', reply });
const inHebrew = (paragraphs: Paragraph[]): boolean => hebrewShare(paragraphs.map((item) => item.text).join('\n'));

export function checkAnswer(store: Store, options: { retry?: boolean } = {}): object {
  const revision = need(store);
  if (revision.done) throw fail('this round is finished: run "aw revise prepare" to start the next one');
  if (!revision.asked.length) return { ready: true, audit: [], groups: [] };
  if (revision.checked) return ready(store, revision);
  if (options.retry && !revision.problems.length) throw fail('no comment waits for a second answer: run "aw revise check" without --retry');
  const paragraphs = dumpFile(revision.dump);
  const texts = textsOf(paragraphs);
  const state = loadState(store);
  const retryAnswer = revision.answers[0]!.replace(/\.txt$/u, '.retry.txt');
  const answer = answersOf(options.retry ? [retryAnswer] : revision.answers);
  if (!options.retry) {
    const { good, bad } = checkPlan(state, answer, revision.asking, texts, revision.settled);
    Object.assign(revision, { outcomes: [...revision.settled, ...good], problems: bad });
    if (bad.length) {
      const again = join(folderOf(store), 'comments-retry.json'); const problems = join(folderOf(store), 'problems.json');
      const ids = new Set(bad.map((item) => item.id));
      writeJson(again, [...state.comments.values()].filter((c) => ids.has(c.id)).map(forResponder));
      writeJson(problems, { problems: bad, editsThatStay: revision.outcomes.flatMap((outcome) => outcome.edits ?? []).map(({ part, p, quote, replacement }) => ({ part, p, quote, replacement })) });
      save(store, revision);
      const { rules, rejections } = paths(store);
      let dump = revision.dump;
      if (revision.book) {
        // a whole book is too long to read again for a few comments
        dump = join(folderOf(store), 'passages-retry.jsonl');
        writeText(dump, dumpLines(around(paragraphs, bad.flatMap(({ id }) => { const c = state.comments.get(id); return c ? [c, ...(c.secondQuote && c.secondQuote.file === undefined ? [c.secondQuote] : [])] : []; }))));
      }
      // the comments on two chapters are asked about alone, last, and need the other chapter again
      const last = named(revision.answers[0]!) === 'responder-last';
      const both = last ? betweenChapters(store, bad.flatMap(({ id }) => state.comments.get(id) ?? []), !revision.book).map((line) => `\n${line}`).join('') : '';
      return { ready: false, usable: good.length, retry: {
        agent: 'academic-writer:comment-responder', answer: retryAnswer,
        prompt: `${responderPrompt(dump, again, rules, rejections)}${both}\nYour earlier answer for these comments could not be used. What was wrong with each, and the edits of the other comments that stay and must not be overlapped, are in: ${problems}\nGive one new outcome for every comment in the comments file, in the same format.`,
      } };
    }
  } else {
    const { good, bad } = checkPlan(state, answer, revision.problems.map((item) => item.id), texts, revision.outcomes);
    const hebrew = inHebrew(paragraphs);
    // the reason of the first answer says more than "no answer" from the second
    const why = new Map(revision.problems.map((item) => [item.id, item.code]));
    const questions = bad.map(({ id, code }) => question(id, (PLAIN[code === 'no-answer' ? why.get(id) ?? code : code] ?? PLAIN.other)[hebrew ? 0 : 1]));
    revision.outcomes.push(...good, ...questions);
    revision.problems = [];
  }
  if (revision.later.length) {
    revision.settled = revision.outcomes;
    const responder = lastResponder(store, revision, state, paragraphs, !revision.book);
    save(store, revision);
    return { ready: false, usable: revision.settled.length, responder, why: 'The comments that speak of two chapters are answered last. Start this agent, save its answer, and run "aw revise check" again.' };
  }
  revision.checked = true;
  prepareAudit(store, revision, revision.outcomes, paragraphs, texts);
  save(store, revision);
  emit(revision.run, 'revise', 'step_end', { step: 'read' }, store.project);
  return ready(store, revision);
}

/** One proposed paragraph, by its place and its exact text: a verdict counts for this text and no other. */
const keyOf = (row: Paragraph): string => createHash('sha256').update(JSON.stringify([row.part, row.p, row.text])).digest('hex');
/** The paragraphs that still have no PASS for exactly the text these outcomes would give them. */
const notPassed = (revision: Revision, outcomes: Outcome[], texts: Texts): ToAudit[] => toAudit(outcomes, texts).filter(({ row }) => !revision.passed.includes(keyOf(row)));
/** Sends to the auditor every paragraph that needs a check and has none, as it would read. The comments and the replies never go. */
function prepareAudit(store: Store, revision: Revision, outcomes: Outcome[], paragraphs: Paragraph[], texts: Texts): void {
  const open = notPassed(revision, outcomes, texts);
  revision.audits = [];
  if (!sourcesFile(store.project)) {
    // nothing to check against: the author is asked about each of these by name
    Object.assign(revision, { unchecked: [...new Set(open.flatMap(({ ids }) => ids))], audited: true });
    return;
  }
  const rows = open.map((entry, i) => ({ ...entry, n: i + 1 }));
  const size = thresholds.review.auditParagraphs;
  if (rows.length) revision.auditRound += 1;
  for (let at = 0; at < rows.length; at += size) {
    // a name of its own for every round, so an answer to an earlier text is never read as one to this text
    const name = `audit-${revision.auditRound}-${String(at / size + 1).padStart(2, '0')}`;
    const file = join(folderOf(store), `${name}.txt`);
    const batch = rows.slice(at, at + size);
    writeText(file, auditBatch(batch.map(({ row, n }) => ({ ...row, p: n })), paragraphs));
    revision.audits.push({ ...auditorFor(store, revision.run, name), entries: batch.map(({ row, ids, n }) => ({ n, key: keyOf(row), ids, text: row.text })) });
  }
  revision.audited = !revision.audits.length;
}

const GROUPS = ['unchecked', 'wording', 'argument', 'answers', 'questions', 'declined'] as const;
type GroupName = typeof GROUPS[number];
const TITLES: Record<GroupName, string> = { unchecked: 'Suggestions whose source was not checked', wording: 'Suggestions on wording', argument: 'Suggestions on the argument', answers: 'Answers, with no change in the text', questions: 'Questions to you', declined: 'Comments not followed, with the reason' };
const NOT_CHECKED = 'This article has no source list, so this change was not checked against its source.';
function groupOf(outcome: Outcome, comment: StoredComment | undefined, revision: Revision): GroupName {
  if (outcome.outcome === 'suggest' && revision.unchecked.includes(outcome.id)) return 'unchecked';
  if (outcome.outcome === 'answer') return 'answers';
  if (outcome.outcome === 'ask-author') return 'questions';
  if (outcome.outcome === 'decline') return 'declined';
  if (comment?.reviewer === 'author') return outcome.touchesCitation ? 'argument' : 'wording';
  return LANGUAGE.includes(comment?.reviewer ?? '') ? 'wording' : 'argument';
}
/** What the phase does next: the auditors still to run, or the groups the author confirms. */
function ready(store: Store, revision: Revision): object {
  if (!revision.audited) return { ready: false, audit: revision.audits.map(({ agent, prompt, answer }) => ({ agent, prompt, answer })) };
  const { comments } = loadState(store);
  const groups = GROUPS.map((name) => ({ group: name, title: TITLES[name], items: revision.outcomes.filter((outcome) => groupOf(outcome, comments.get(outcome.id), revision) === name).map((outcome) => {
    const c = comments.get(outcome.id);
    return {
      id: outcome.id, from: c?.reviewer === 'author' ? c.author || 'you' : DISPLAY[c?.reviewer ?? ''] ?? c?.reviewer, about: c ? wordsOf(c) : '', comment: c?.body ?? '',
      ...(outcome.edits ? { changes: outcome.edits.map(({ quote, replacement }) => ({ from: quote, to: replacement })) } : {}), reply: outcome.reply,
      ...(name === 'unchecked' ? { note: NOT_CHECKED } : {}),
    };
  }) })).filter((group) => group.items.length).map((group) => ({ ...group, count: group.items.length }));
  return { ready: true, audit: [], groups };
}

// ---------------------------------------------------------------- audit: suggestions near a citation

const FINDINGS: Record<string, [hebrew: string, english: string]> = {
  'missing-citation': ['יש כאן טענה בלי הפניה למקור', 'a claim here has no reference'],
  'metadata-mismatch': ['פרטי המקור בהערה אינם תואמים לרשימת המקורות', 'the details of the source in the note do not match the source list'],
  'missing-anchor': ['הפרשנות אינה נשענת על מילים מסוימות במקור', 'the interpretation does not rest on particular words of the source'],
  'page-mismatch': ['הטענה לא נמצאה בעמוד שההערה מפנה אליו', 'the claim was not found on the page the note names'],
  'quote-mismatch': ['הציטוט אינו תואם למקור', 'the quotation does not match the source'],
  'unsupported-by-source': ['המקור אינו תומך בטענה', 'the source does not support the claim'],
  unverified: ['לא היה אפשר לבדוק את הטענה מול המקור', 'the claim could not be checked against its source'],
};
function refusedByAuditor(id: string, feedback: string, checked: boolean, text: string, hebrew: boolean): Outcome {
  const issue = issuesOf(feedback)[0] ?? '';
  const finding = (FINDINGS[checked ? citationCategory(issue) : 'unverified'] ?? FINDINGS.unverified)[hebrew ? 0 : 1];
  const claim = quotedIn(issue, text);
  const where = claim ? `: "${claim}"` : '';
  return question(id, hebrew
    ? `עלתה כאן הצעה לשינוי, אבל בבדיקת המקורות התברר ש${finding}${where}. לכן ההצעה לא נרשמה. מה המקור לדברים, או מה נכון לכתוב כאן?`
    : `A change came up here, but the check of the sources showed that ${finding}${where}. So the suggestion was not written. What is the source, or what should stand here?`);
}
const letters = (text: string): string => text.replace(/\[NEEDS REVIEW[^\]]*\]/gu, '').normalize('NFC').replace(/[^\p{L}\p{N}]+/gu, '');
/** An auditor's row that answers for this paragraph. A PASS brings the paragraph back, so one that was given for another text does not count. */
const answers = (row: Record<string, unknown>, { n, text }: Audited): boolean => row.paragraphIndex === n
  && (row.verdict === 'FAIL' || row.verdict === 'PARTIAL' || (row.verdict === 'PASS' && letters(String(row.taggedText ?? '')).includes(letters(text))));
/** Reads the auditor's verdicts. A suggestion is kept only when every paragraph it changes passed; without a verdict it did not pass. */
export function auditAnswer(store: Store, options: { final?: boolean } = {}): object {
  const revision = need(store);
  if (!revision.checked) throw fail('the responder\'s answer was not checked yet: run "aw revise check" first');
  if (revision.audited) return ready(store, revision);
  const again: Who[] = []; const verdicts = new Map<number, { verdict: string; feedback: string }>();
  for (const { agent, prompt, answer, entries } of revision.audits) {
    const got = existsSync(answer) ? parseAnswer(readText(answer)) : undefined;
    const rows = isRecord(got) && Array.isArray(got.results) ? got.results.filter(isRecord) : [];
    const found = entries.map((entry) => rows.filter((row) => answers(row, entry)));
    if (rows.length !== entries.length || found.some((list) => list.length !== 1)) again.push({ agent, prompt, answer });
    else found.forEach(([row], i) => verdicts.set(entries[i].n, { verdict: String(row.verdict), feedback: String(row.feedback ?? '') }));
  }
  if (again.length && !options.final) return { ready: false, again };
  const paragraphs = dumpFile(revision.dump);
  const hebrew = inHebrew(paragraphs);
  for (const { entries } of revision.audits) for (const { n, key, ids, text } of entries) {
    const row = verdicts.get(n);
    if (row?.verdict === 'PASS') { revision.passed.push(key); continue; }
    const refused = refusedByAuditor('', row?.feedback ?? '', row?.verdict === 'FAIL', text, hebrew);
    revision.outcomes = revision.outcomes.map((outcome) => outcome.outcome === 'suggest' && ids.includes(outcome.id) ? { ...refused, id: outcome.id } : outcome);
  }
  // a suggestion that fell away changes how the other paragraphs it touched would read, so those are asked about again
  prepareAudit(store, revision, revision.outcomes.filter((outcome) => !revision.leftOut.includes(outcome.id)), paragraphs, textsOf(paragraphs));
  save(store, revision);
  return ready(store, revision);
}

// ---------------------------------------------------------------- build: the next Word file

const AUTHOR = 'Revision (Claude)';
function applyInput(outcomes: Outcome[], state: ReviewState): object {
  // a thread that is gone gets no reply: Word gives its number to another comment. The author reads the reply in the message.
  const here = outcomes.filter(({ id }) => !threadGone(state.comments.get(id)));
  const thread = (id: string): object => { const c = state.comments.get(id); return { id, wordId: c?.wordId, ...(c?.paraId ? { paraId: c.paraId } : {}) }; };
  return {
    v: 1, comments: [],
    suggestions: outcomes.flatMap(({ id, edits }) => (edits ?? []).map(({ part, p, quote, occurrence, replacement }) => ({ id, author: AUTHOR, part, p, quote, occurrence, replacement }))),
    replies: here.map(({ id, reply }) => ({ ...thread(id), author: AUTHOR, body: reply })),
    // a comment that got a suggestion is solved; one that was only answered stays open for the author
    resolved: here.filter((outcome) => outcome.outcome === 'suggest').map(({ id }) => ({ ...thread(id), resolved: true })),
  };
}
/** One new Word file, or the ids of suggestions Word cannot hold; then the file is taken away again, because their comments must not end up resolved. */
function writeWord(store: Store, revision: Revision, word: string, outcomes: Outcome[], state: ReviewState): { next: Next; unmade: Set<string> } {
  const file = join(folderOf(store), 'apply.json');
  const input = applyInput(outcomes, state);
  const problems = shapeProblems('applyInput', input);
  if (problems.length) throw fail(`the list of changes is not in the expected form: ${problems.slice(0, 3).join('; ')}`);
  writeJson(file, input);
  const next = applyNext(store, word, file, 'revise', { run: revision.run, outcomes });
  const unmade = new Set(next.result.skipped.filter((item) => item.what === 'suggestion').map((item) => item.id));
  if (unmade.size) next.discard();
  return { next, unmade };
}
function byHand(outcome: Outcome, hebrew: boolean): Outcome {
  const changes = (outcome.edits ?? []).map(({ quote, replacement }) => hebrew ? `במקום "${quote}": "${replacement}"` : `instead of "${quote}": "${replacement}"`).join('; ');
  return question(outcome.id, `${hebrew ? 'את השינוי הזה אי אפשר לרשום בקובץ כהצעה, ואפשר להכניס אותו ביד' : 'This change cannot be written into the file as a suggestion; it can be made by hand'}: ${changes}. ${outcome.reply}`);
}

const about = (c: StoredComment | undefined): string => !c || !wordsOf(c) ? 'the article as a whole' : `"${wordsOf(c)}"${c.quote ? '' : ' (no longer in the text)'}`;
function summary(store: Store, revision: Revision, chosen: Outcome[], word: string, skipped: ApplyResult['skipped'], wrote: boolean): string {
  const { comments } = loadState(store);
  const of = (name: Outcome['outcome']): Outcome[] => chosen.filter((outcome) => outcome.outcome === name);
  const lines: string[] = [];
  const block = (title: string, rows: string[]): void => { if (rows.length) lines.push(`${title}:`, ...rows.map((row) => `- ${row}`)); };
  block(`Questions for you (${of('ask-author').length})`, of('ask-author').map((outcome) => `${about(comments.get(outcome.id))}: ${outcome.reply}`));
  lines.push(`Suggestions in the text: ${of('suggest').length} (their comments are marked resolved)`, `Answered without a change: ${of('answer').length} (these stay open)`, `Not followed, with the reason: ${of('decline').length} (these stay open)`);
  const left = revision.outcomes.length - chosen.length;
  if (left) lines.push(`Left out as you asked: ${left} (these stay open and will come up again)`);
  block(`Already went through ${thresholds.review.reviseRounds} rounds, so they are yours to settle`, revision.atLimit.map((id) => `${about(comments.get(id))}: ${comments.get(id)?.body ?? ''}`));
  const unplaced = new Set(skipped.filter((item) => item.what === 'reply').map((item) => item.id));
  block('Replies that could not be placed under their comment in Word', chosen.filter((outcome) => unplaced.has(outcome.id)).map((outcome) => `${about(comments.get(outcome.id))}: ${outcome.reply}`));
  const unchecked = of('suggest').filter((outcome) => revision.unchecked.includes(outcome.id)).length;
  if (unchecked) lines.push(`Written at your word without a check against the source: ${unchecked}`);
  lines.push(`Word file: ${word}${wrote ? '' : ' (nothing new to write, so no new file was made)'}`);
  if (wrote) lines.push('Next: open the new file in Word, accept or reject each suggestion, reply to the questions under their comments, save and close it, then run /academic-writer:write revise again.');
  return lines.join('\n');
}

/** Nothing that rests on a source is written without a PASS for exactly the text the chosen outcomes give together, or, when the article has no source
 * list, without the author's word on it. Decided here again from the text, whatever was recorded before. Returns the audits that are missing. */
function missingAudits(store: Store, revision: Revision, chosen: Outcome[], paragraphs: Paragraph[], confirmed: string[]): object | undefined {
  const texts = textsOf(paragraphs);
  const open = notPassed(revision, chosen, texts);
  if (!open.length) return undefined;
  prepareAudit(store, revision, chosen, paragraphs, texts);
  if (revision.audited) {
    const unasked = revision.unchecked.filter((id) => !confirmed.includes(id) && !confirmed.includes('all'));
    if (unasked.length) throw fail(`the source of ${unasked.length} suggestion(s) was not checked, because the article has no source list. Ask the author about each, then name those they agreed to with --confirm-unchecked and the others with --leave-out: ${unasked.join(', ')}`);
    return undefined;
  }
  save(store, revision);
  return {
    wrote: false, needsAudit: true, paragraphs: open.map(({ row }) => ({ part: row.part, p: row.p, begins: Array.from(row.text).slice(0, 60).join('') })),
    why: 'These paragraphs would read differently from what was checked against the sources, so nothing was written. Run the audits and "aw revise audit", then this command again.',
    audit: revision.audits.map(({ agent, prompt, answer }) => ({ agent, prompt, answer })),
  };
}

export function buildRevision(store: Store, options: { leaveOut?: string[]; confirmUnchecked?: string[] } = {}): object {
  const revision = need(store);
  if (revision.done) return { wrote: false, ...revision.done };
  if (!revision.checked || (revision.asked.length && !revision.audited)) throw fail('the answers are not checked yet: finish "aw revise check" and "aw revise audit" first');
  const state = loadState(store);
  const names = options.leaveOut ?? [];
  const group = (outcome: Outcome): string => groupOf(outcome, state.comments.get(outcome.id), revision);
  const unknown = names.filter((name) => !(GROUPS as readonly string[]).includes(name) && !revision.outcomes.some((outcome) => outcome.id === name));
  if (unknown.length) throw fail(`--leave-out names something that is not in this round: ${unknown.join(', ')}`);
  let chosen = revision.outcomes.filter((outcome) => !names.includes(outcome.id) && !names.includes(group(outcome)));
  const finished = finishedRound(store, revision.run);
  const counts = (list: Outcome[]): Record<string, number> => Object.fromEntries((['ask-author', 'suggest', 'answer', 'decline'] as const).map((name) => [name, list.filter((outcome) => outcome.outcome === name).length]));
  if (finished) { // the file was written and recorded, and the command was stopped before it could say so
    revision.done = { word: finished.word, counts: counts(finished.outcomes), message: summary(store, revision, finished.outcomes, finished.word, [], true) };
    save(store, revision);
    return { wrote: true, ...revision.done };
  }
  const word = resolve(store.project, revision.word);
  if (!chosen.length) return { wrote: false, word: revision.word, counts: counts([]), message: summary(store, revision, [], revision.word, [], false) };
  requireSameFile(store, revision.word, 'revise');
  if (!existsSync(word)) throw fail(`there is no file ${revision.word}`);
  inProject(store.project, word, 'revise');
  refuseOpen(word, 'revise');
  if (fileRef(store, word).sha256 !== revision.sha256) throw fail(`${revision.word} was changed after it was read. Run "aw revise prepare" again, so that nothing you wrote is missed.`);
  requireCurrent(store, word, 'revise', revision.sha256);

  const paragraphs = dumpFile(revision.dump);
  revision.leftOut = revision.outcomes.filter((outcome) => !chosen.includes(outcome)).map((outcome) => outcome.id);
  let next: Next;
  for (;;) {
    const missing = missingAudits(store, revision, chosen, paragraphs, options.confirmUnchecked ?? []);
    if (missing) return missing;
    const tried = writeWord(store, revision, word, chosen, state);
    next = tried.next;
    if (!tried.unmade.size) break;
    // without these the paragraphs read differently, so the check above runs again
    const settle = (list: Outcome[]): Outcome[] => list.map((outcome) => tried.unmade.has(outcome.id) ? byHand(outcome, inHebrew(paragraphs)) : outcome);
    chosen = settle(chosen); revision.outcomes = settle(revision.outcomes);
    save(store, revision);
  }
  const outcomes = chosen; const { result } = next;
  const gone = outcomes.filter(({ id }) => threadGone(state.comments.get(id))).map(({ id }) => ({ id, what: 'reply' as const, reason: 'no-parent-comment' }));
  emit(revision.run, 'revise', 'step_start', { step: 'update-draft' }, store.project);
  const now = result.wrote && result.out ? shown(store, result.out) : revision.word;
  const message = next.record((from) => {
    recordRevision(store, outcomes, textsOf(paragraphs), result, result.wrote && result.out ? textsOf(dumpArticle(result.out)) : undefined, { from });
    const text = summary(store, revision, outcomes, now, [...result.skipped, ...gone], result.wrote);
    revision.done = { word: now, counts: counts(outcomes), message: text };
    save(store, revision);
    return text;
  });
  emit(revision.run, 'revise', 'step_end', { step: 'update-draft' }, store.project);
  return { wrote: result.wrote, word: now, counts: counts(outcomes), message };
}

// ---------------------------------------------------------------- command line

export const REVISE_COMMANDS = ['prepare', 'check', 'audit', 'build'];
const USAGE = `expected aw revise <command> --article <file.docx or file.md>, one of:
  prepare  [--run <id>] [--take current|given]
  check    [--retry]
  audit    [--final]
  build    [--leave-out <comment id or group>,...] [--confirm-unchecked <comment id>,...|all]`;

/** Exit codes: 0 done, 2 refused or a bad call, 3 the file is open in Word, 4 nothing written because paragraphs still need the auditor. */
export function runReviseCli(args: string[]): number {
  const value = (name: string): string | undefined => {
    const at = args.indexOf(name);
    if (at < 0) return undefined;
    const next = args[at + 1];
    if (!next || next.startsWith('--')) throw fail(`${name} needs a value\n${USAGE}`);
    return next;
  };
  const list = (name: string): string[] => (value(name) ?? '').split(',').map((item) => item.trim()).filter(Boolean);
  try {
    const command = args[0] ?? '';
    if (!REVISE_COMMANDS.includes(command)) throw fail(USAGE);
    const article = value('--article');
    if (!article) throw fail(`--article is required\n${USAGE}`);
    const project = projectDir(); dataDir();
    const store = openStore(project, resolve(project, article));
    const run = value('--run'); const take = value('--take');
    if (run !== undefined && !/^[A-Za-z0-9][\w-]*$/u.test(run)) throw fail('--run may hold only Latin letters, digits and hyphens');
    if (take !== undefined && take !== 'current' && take !== 'given') throw fail('--take must be current or given');
    const result = command === 'prepare' ? prepareRevision(store, { ...(run ? { run } : {}), ...(take ? { take } : {}) })
      : command === 'check' ? checkAnswer(store, { retry: args.includes('--retry') })
        : command === 'audit' ? auditAnswer(store, { final: args.includes('--final') })
          : buildRevision(store, { leaveOut: list('--leave-out'), confirmUnchecked: list('--confirm-unchecked') });
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
    return 'needsAudit' in result ? 4 : 0;
  } catch (error) {
    const message = error instanceof Error ? error.message : 'ERROR revise: unknown failure';
    process.stderr.write(`${message}\n`);
    return message.includes('is open in Word') ? 3 : 2;
  }
}
