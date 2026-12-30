// The mechanical half of `/academic-writer:write review`: `aw review prepare|collect|gemini|checker|build`.
// The phase file only spawns the agents that `prepare` lists and saves their answers to the paths it names;
// everything else (which reviewers, what they read, what enters the store, what goes into Word) is here.
// Paragraph texts, comments and answers are the author's data: they are written to files in the review folder
// and never to activity events, and never printed except where the author asked for them (the scorecard).
import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { existsSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, extname, join, relative, resolve } from 'node:path';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { emit, startRunOnce } from './activity.ts';
import { addComments, checkComment, fileRef, importRead, knownForRead, loadState, markApplied, markReviewer, markVerdicts, openStore, readEvents as readStoreEvents, returnTo, shapeProblems, splitName, textsOf, wasRejected, wordsOf, wordsStand, writable, type AddResult, type ApplyResult, type NewComment, type ReadResult, type ReviewState, type Reviewer, type Store, type StoredComment, type Texts } from './comments.ts';
import { dataDir, inProject, projectDir, pluginRoot } from './paths.ts';
import { allowedEnv } from './library/backends.ts';
import { programPath, runScript } from './python.ts';
import { inWork, removeWork, writeWork } from './work-files.ts';
import { applyNext, strayCopies } from './writes.ts';
import { foreignVoice, ownVoiceFile } from './voice-owner.ts';
import { runChecks, runLane, sectionsOf, unknownWords, type Lane, type Paragraph } from './review.ts';

export const SUBSTANCE = ['logic', 'flow', 'citations', 'scorecard'] as const;
export const LANGUAGE = ['hebrew', 'grammar', 'proofread'] as const;
export type Member = typeof SUBSTANCE[number] | typeof LANGUAGE[number];
const ALL: readonly Member[] = [...SUBSTANCE, ...LANGUAGE];
export type RoundName = 'substance' | 'language' | 'all';
export const DISPLAY: Record<string, string> = { logic: 'Logic', flow: 'Flow', citations: 'Citations', scorecard: 'Scorecard', hebrew: 'Hebrew', grammar: 'Grammar', proofread: 'Proofreader', editor: 'Editor' };
/** The store has no `scorecard` reviewer: its run is recorded as the editor's. Its comments go to the reviewer each dimension belongs to. */
const stateName = (member: Member): Reviewer => member === 'scorecard' ? 'editor' : member;
const SCORE_COMMENT: Record<string, { reviewer: Reviewer; category: string }> = {
  structure: { reviewer: 'flow', category: 'balance' },
  argument_logic: { reviewer: 'logic', category: 'reasoning-gap' },
  citation_completeness: { reviewer: 'citations', category: 'missing-citation' },
  source_coverage: { reviewer: 'citations', category: 'source-coverage' },
  writing_quality: { reviewer: 'editor', category: 'wording' },
  academic_conventions: { reviewer: 'editor', category: 'transition' },
};

/** One chapter as a round of its own, or the comparison of the chapters. */
type BookPart = { id: string; title: string };
export type Part = { agent: string; prompt: string; answer: string; retry: string; indexes?: number[] };
export type Entry = { engine: 'claude' | 'gemini'; parts: Part[] };
/** `round/round.json` in the review folder: what this run asked for, and what is still waiting for the second reader. */
export type Round = {
  v: 1; run: string; /** This round is one chapter of a book, which closes the run and builds a one-file book once. */ book?: BookPart; round: RoundName | null; geminiOnly: boolean;
  /** The Word file the reviewers read. */ word: string; dump: string;
  reviewers: Partial<Record<Member, Entry>>; notRun: { reviewer: string; why: string }[];
  /** Comment ids kept over runs: not yet judged by the checker, written by Gemini, found by the code checks. */
  unchecked: string[]; gemini: string[]; checks: string[];
  refused: Record<string, number>; chat: string[];
  /** Suggestions that repeat a change the author already rejected: only in the report. */
  rejectedBefore?: StoredComment[];
};

const fail = (reason: string): Error => new Error(`ERROR review: ${reason}`);
export const readText = (path: string): string => readFileSync(path, 'utf8').replace(/^\uFEFF/u, '');
/** The path itself, once it is certain that it lies in one article's review folder. Everything that is written or deleted here passes through this, so neither
 * a bad name in a saved file nor a link can lead it anywhere else. */
export function inReview(path: string): string {
  try {
    if (/[\\/]\.academic-helper[\\/]reviews[\\/][^\\/]/u.test(resolve(path))) return inWork(path);
  } catch { /* said below */ }
  throw fail(`${path} is not inside the review folder of an article, or a link there leads outside, so nothing was written or deleted`);
}
export const writeText = (path: string, text: string): void => writeWork(inReview(path), text);
export const writeJson = (path: string, value: unknown): void => writeText(path, `${JSON.stringify(value, null, 2)}\n`);
export const remove = (path: string): void => removeWork(inReview(path));
/** Where a round keeps its files. The chapters of a book in one Word file share the store and have a folder each. */
export const roundFolder = (store: Store): string => inReview(store.scope ? join(store.folder, 'rounds', store.scope) : join(store.folder, 'round'));
const roundFile = (store: Store): string => join(roundFolder(store), 'round.json');
const flowOf = (round: Round): 'review' | 'book' => round.book ? 'book' : 'review';
/** Every round this store has, so that a build knows each comment that nobody judged and who wrote it. */
function allRounds(store: Store): Round[] {
  const scopes = join(store.folder, 'rounds');
  const names = existsSync(scopes) ? readdirSync(scopes) : [];
  const { scope: _scope, chapter: _chapter, ...whole } = store;
  return [whole, ...names.map((scope) => ({ ...whole, scope }))].flatMap((one) => loadRound(one) ?? []);
}
/** What is kept of a round. Prompts and paths are not: they are made again from the review folder when the round is read. */
export function saveRound(store: Store, round: Round): void {
  const { v, run, book, round: name, geminiOnly, word, reviewers, notRun, unchecked, gemini, checks, refused, chat, rejectedBefore } = round;
  // written beside and then renamed, so a stop in the middle leaves the old record whole
  const file = roundFile(store);
  writeJson(`${file}.new`, { v, run, ...(book ? { book } : {}), round: name, geminiOnly, file: basename(word), reviewers: Object.keys(reviewers), notRun, unchecked, gemini, checks, refused, chat, ...(rejectedBefore ? { rejectedBefore } : {}) });
  renameSync(`${file}.new`, inReview(file));
}
/** The path of one of the article's own Word files, from the name kept in a saved round; undefined for any other name, which could lead elsewhere. */
export function ownFile(store: Store, name: unknown): string | undefined {
  const folder = dirname(resolve(store.project, store.article));
  if (typeof name !== 'string' || basename(name) !== name || /[\\/:\0]/u.test(name) || !/\.docx$/iu.test(name) || splitName(name).stem !== splitName(store.article).stem) return undefined;
  return relative(store.project, join(folder, name)).replace(/\\/gu, '/');
}
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
/** A saved round as this program would have made it: names from the closed lists and comment ids are taken from it, everything else is made anew or dropped. Undefined when it is not one of ours. */
function readRound(store: Store, raw: unknown): Round | undefined {
  if (!isRecord(raw) || typeof raw.run !== 'string' || !RUN_ID.test(raw.run) || typeof raw.geminiOnly !== 'boolean' || ![null, 'substance', 'language', 'all'].includes(raw.round as string | null)) return undefined;
  const names: unknown[] = Array.isArray(raw.reviewers) ? raw.reviewers : isRecord(raw.reviewers) ? Object.keys(raw.reviewers) : [null];
  const isMember = (name: unknown): name is Member => (ALL as readonly unknown[]).includes(name);
  if (!names.every(isMember)) return undefined;
  const { book } = raw;
  const scope = store.scope;
  if (book === undefined ? scope !== undefined : !isRecord(book) || typeof book.title !== 'string' || typeof book.id !== 'string' || !/^(?:ch-[0-9a-f]{8}|comparison)$/u.test(book.id) || (scope !== undefined && book.id !== scope)) return undefined;
  const ids = (value: unknown): string[] | undefined => Array.isArray(value) && value.every((id) => typeof id === 'string' && /^c-[0-9a-f]{12}$/u.test(id)) ? value as string[] : undefined;
  const [unchecked, gemini, checks] = [ids(raw.unchecked), ids(raw.gemini), ids(raw.checks)];
  if (!unchecked || !gemini || !checks) return undefined; // without these a comment nobody judged could go into Word
  const list = (value: unknown): unknown[] => Array.isArray(value) ? value : [];
  const rejected = list(raw.rejectedBefore).filter((c): c is StoredComment => !shapeProblems('comment', c).length);
  const round: Round = {
    v: 1, run: raw.run, ...(isRecord(book) ? { book: { id: String(book.id), title: String(book.title) } } : {}), round: raw.round as RoundName | null, geminiOnly: raw.geminiOnly,
    word: ownFile(store, raw.file) ?? loadState(store).file?.path ?? '', dump: join(roundFolder(store), 'article.jsonl'), reviewers: {},
    notRun: list(raw.notRun).flatMap((item) => isRecord(item) && isMember(item.reviewer) && typeof item.why === 'string' ? [{ reviewer: item.reviewer, why: item.why }] : []),
    unchecked, gemini, checks, refused: Object.fromEntries(Object.entries(isRecord(raw.refused) ? raw.refused : {}).filter((entry): entry is [string, number] => isMember(entry[0]) && typeof entry[1] === 'number')),
    chat: list(raw.chat).filter((line): line is string => typeof line === 'string'), ...(rejected.length ? { rejectedBefore: rejected } : {}),
  };
  const article = names.length && !round.geminiOnly && existsSync(round.dump) ? dumpFile(round.dump) : [];
  for (const name of names) round.reviewers[name] = { engine: round.geminiOnly ? 'gemini' : 'claude', parts: round.geminiOnly ? [] : partsOf(store, round, name, article) };
  return round;
}
export function loadRound(store: Store): Round | undefined {
  if (!existsSync(roundFile(store))) return undefined;
  let raw: unknown;
  try { raw = JSON.parse(readText(roundFile(store))); } catch { raw = undefined; }
  const round = readRound(store, raw);
  if (!round) throw fail(`the record of this round is damaged or was changed by hand: ${roundFile(store)}. Move that file away and prepare the review again. The comments and the Word files stay as they are.`);
  return round;
}
function needRound(store: Store): Round {
  const round = loadRound(store);
  if (!round) throw fail('nothing was prepared for this article: run "aw review prepare" first');
  return round;
}

/** Puts a reviewer's comments in the store, except a change the author already rejected, which the round keeps for the report. */
function addReviewed(store: Store, round: Round, values: unknown[], texts: Texts, reviewer?: string): AddResult {
  const result = addComments(store, values, texts, reviewer, { skipRejected: true });
  keepRejected(round, result.rejectedBefore ?? []);
  return result;
}
function keepRejected(round: Round, comments: StoredComment[]): void {
  if (comments.length) round.rejectedBefore = [...new Map([...(round.rejectedBefore ?? []), ...comments].map((c) => [c.id, c])).values()];
}

// ---------------------------------------------------------------- the Word file

/** The small `~$` file Word keeps beside a document while it is open (the same names as docx_comments.word_owner_file). */
export function wordOwnerFile(path: string): string | undefined {
  const name = basename(path);
  const stem = Array.from(name.slice(0, name.length - extname(name).length)).length;
  const short = Array.from(name).slice(Math.max(0, Math.min(2, stem - 6))).join('');
  return [name, short].map((tail) => join(dirname(path), `~$${tail}`)).find((owner) => existsSync(owner));
}
export function refuseOpen(path: string, command = 'review'): void {
  if (wordOwnerFile(path)) throw new Error(`ERROR ${command}: the file "${basename(path)}" is open in Word. Save it, close it and run this again.`);
}

export function python(script: string, args: string[]): { status: number; stdout: string; stderr: string } {
  const result = runScript(script, args);
  if (result.error) throw fail(result.error.message);
  return result;
}

/** The paragraphs of a Word file. Pandoc's block quotation style is named so that every guard knows it is a quotation. */
export function dumpArticle(file: string): Paragraph[] {
  const run = python('docx_review.py', ['dump', resolve(file)]);
  if (run.status !== 0) throw fail(run.stderr.trim() || `${basename(file)} could not be read`);
  return run.stdout.split('\n').filter((line) => line.trim()).map((line) => JSON.parse(line) as Paragraph)
    .map((item) => item.style === 'BlockText' ? { ...item, style: 'Quote' } : item);
}
export const dumpLines = (paragraphs: object[]): string => paragraphs.map((item) => `${JSON.stringify(item)}\n`).join('');

export const hebrewShare = (text: string): boolean => (text.match(/[א-ת]/gu)?.length ?? 0) >= (text.match(/[A-Za-z]/gu)?.length ?? 0);

/** Markdown with nothing in it that makes a converter open another file. An exclamation mark before a bracket is what makes a picture, so without it none is left. */
export function withoutFiles(markdown: string): string {
  return markdown.replace(/!\[[^\]]*\]\([^()\n]*\)(?:\{[^}\n]*\})?/gu, '')
    .replace(/<\/?(?:img|picture|source|object|embed|iframe|audio|video|svg|image|link|script)\b[^>]*>/giu, '').replace(/\\(?:input|include|includegraphics|import|subimport|lstinputlisting|verbatiminput)\b\*?(?:\[[^\]]*\])?(?:\{[^}]*\})*/gu, '')
    .replace(/!+(?=\[)/gu, ''); // last, because taking something out can bring the two together
}
/** Pandoc's document tree without any picture. A picture is the only thing in it that makes the Word writer open a file. */
function withoutImages(node: unknown, dropped: () => void): unknown {
  if (Array.isArray(node)) return node.flatMap((item) => {
    if (typeof item === 'object' && item !== null && (item as { t?: unknown }).t === 'Image') { dropped(); return []; }
    return [withoutImages(item, dropped)];
  });
  return typeof node === 'object' && node !== null ? Object.fromEntries(Object.entries(node).map(([key, value]) => [key, withoutImages(value, dropped)])) : node;
}
/** A Word file built from Markdown: right to left for Hebrew, footnotes and straight quotation marks kept, never over a file. */
function fromMarkdown(markdown: string, out: string): { warning?: string } {
  const temp = join(dirname(out), `.aw-${randomBytes(6).toString('hex')}.docx`); const copy = temp.replace(/docx$/u, 'md');
  const rtl = hebrewShare(readText(markdown)) ? ['-M', 'dir=rtl', '-M', 'lang=he'] : [];
  const program = programPath('pandoc');
  if (!program) throw fail('pandoc is not installed. It is a free converter, needed to make the Word file from Markdown (https://pandoc.org/installing.html). Or give the Word file itself.');
  // an empty folder of its own to run in: beside the article a file of the project could be taken for a program or for a setting of pandoc
  const empty = mkdtempSync(join(tmpdir(), 'aw-pandoc-')); const env = allowedEnv(process.env, 'script');
  // whole paths, because a name that starts with "-" would be read as an option; the sandbox keeps the Markdown from pulling in other files
  const pandoc = (args: string[]): ReturnType<typeof spawnSync> => spawnSync(program, args, { cwd: empty, env, encoding: 'utf8', windowsHide: true });
  const toWord = (sandbox: string[], from: string, format: string): ReturnType<typeof spawnSync> => pandoc([...sandbox, '-f', format, '-t', 'docx', '-o', resolve(temp), ...rtl, resolve(from)]);
  const tree = temp.replace(/docx$/u, 'json');
  try {
    let result = toWord(['--sandbox'], markdown, 'markdown-smart');
    let pictures = /Could not fetch resource/u.test(String(result.stderr));
    if (result.status !== 0 && /option.*--sandbox/iu.test(String(result.stderr))) {
      // before pandoc 2.15 there is no sandbox: what could pull in another file is taken out of a copy, the copy is read into
      // pandoc's own tree, and every picture that is left there (the metadata block can hide one) is dropped before the Word file is written
      const text = readText(markdown); const safe = withoutFiles(text);
      writeFileSync(copy, safe, { encoding: 'utf8', flag: 'wx' });
      pictures = safe !== text;
      result = pandoc(['-f', 'markdown-smart-raw_html-raw_tex-raw_attribute', '-t', 'json', '-o', resolve(tree), resolve(copy)]);
      if (result.status === 0) {
        const kept = withoutImages(JSON.parse(readText(tree)) as unknown, () => { pictures = true; });
        writeFileSync(tree, JSON.stringify(kept), 'utf8');
        result = toWord([], tree, 'json');
      }
    }
    if (result.error || result.status !== 0) throw fail(`pandoc could not make the Word file: ${(result.error?.message ?? String(result.stderr)).trim()}`);
    if (existsSync(out)) throw fail(`there is already a file named ${basename(out)}`);
    renameSync(temp, out);
    return pictures ? { warning: `The pictures of ${basename(markdown)} are not in the Word file that was made from it. Put them in by hand in Word.` } : {};
  } finally { for (const file of [temp, copy, tree, empty]) rmSync(file, { recursive: true, force: true }); }
}

export type Take = 'current' | 'given';
export type WordChoice = { choose: true; current: string; currentIsThere: boolean; given: string; why: string };
/** The Word file the article goes on from: undefined when the review recorded none, or the question to the author when they named another one and the recorded one
 * is gone, or when they named a review copy that is not the current one. With `always` every other name is asked about. What was done in Word is read only from
 * the file this gives, never from one that happened to be there. */
export function whichWord(store: Store, take: Take | undefined, command: string, always = false): string | WordChoice | undefined {
  const { file: recorded } = loadState(store);
  if (!recorded) return undefined;
  const article = resolve(store.project, store.article); const current = resolve(store.project, recorded.path);
  const there = existsSync(current);
  if (/\.docx$/iu.test(article) && existsSync(article) && fileRef(store, article).path !== recorded.path) {
    if (take === 'given') return article;
    if (take === undefined && (always || !there || splitName(article).round > 0)) return {
      choose: true, current: recorded.path, currentIsThere: there, given: relative(store.project, article).replace(/\\/gu, '/'),
      why: `The file you named is not the latest one of this review${there ? '' : ', and the latest one is not there'}. Only one of them can be the article from here on.`,
    };
  }
  if (!there) throw new Error(`ERROR ${command}: the current Word file of this review is ${recorded.path}, and it is not there. Put it back, or name another Word file of this article.`);
  return current;
}
/** Asks which file holds, or, once the author has chosen, makes the article go on from that one. */
export function settleWord(store: Store, take: Take | undefined, command: string): WordChoice | undefined {
  const word = whichWord(store, take, command);
  if (typeof word === 'object') return word;
  if (take === 'given' && word !== undefined && fileRef(store, word).path !== loadState(store).file?.path) {
    inProject(store.project, word, command);
    refuseOpen(word, command);
    // a file the review never recorded is read now, and is the current one from here on
    if (!returnTo(store, word)) sync(store, word, store.folder, command);
  }
  return undefined;
}

/** The article's current Word file: the one the review recorded, else the Word file itself, else one made from the Markdown. Always one that is really in the project.
 * `toRecognise`: only the words are looked at, to tell which chapter a file holds after its name changed; then the file at hand will do when the recorded one is gone. */
export function currentWord(store: Store, toRecognise = false): { path: string; created: boolean; warning?: string } {
  const word = findWord(store, toRecognise);
  inProject(store.project, word.path);
  return word;
}
function findWord(store: Store, toRecognise: boolean): { path: string; created: boolean; warning?: string } {
  const article = resolve(store.project, store.article);
  const recorded = loadState(store).file;
  if (recorded) {
    const path = resolve(store.project, recorded.path);
    if (existsSync(path)) return { path, created: false };
    const there = /\.docx$/iu.test(article) && existsSync(article);
    if (toRecognise && there) return { path: article, created: false };
    const other = there ? `review or revise ${basename(article)} by itself, and choose there to go on from it` : 'name another Word file of this article';
    throw fail(`the current Word file of this review is ${recorded.path}, and it is not there. Put it back, or ${other}.`);
  }
  if (/\.docx$/iu.test(article)) {
    if (!existsSync(article)) throw fail(`there is no file ${store.article}`);
    return { path: article, created: false };
  }
  if (!/\.(md|markdown)$/iu.test(article)) throw fail('--article must be a .docx or .md file');
  const beside = join(dirname(article), `${splitName(article).stem}.docx`);
  if (existsSync(beside)) return { path: beside, created: false };
  if (!existsSync(article)) throw fail(`there is no file ${store.article}`);
  inProject(store.project, article);
  return { path: beside, created: true, ...fromMarkdown(article, beside) };
}

/** Brings the store up to date with the Word file: what the author did there, and where every comment sits now. */
export function sync(store: Store, word: string, folder = roundFolder(store), command = 'review'): { paragraphs: Paragraph[]; read: ReadResult } {
  refuseOpen(word, command);
  inProject(store.project, word, command);
  const paragraphs = dumpArticle(word);
  const known = join(folder, 'known.json');
  writeJson(known, knownForRead(loadState(store)));
  const run = python('docx_review.py', ['read', word, '--known', known]);
  if (run.status !== 0) throw fail(run.stderr.trim() || `${basename(word)} could not be read`);
  const read = JSON.parse(run.stdout) as ReadResult;
  importRead(store, read, textsOf(paragraphs), word);
  return { paragraphs, read };
}

// ---------------------------------------------------------------- which reviewers

export const sourcesFile = (project: string): string | undefined => ['sources.json', 'evidence.json'].map((name) => join(project, '.academic-helper', name)).find((path) => existsSync(path));
export function unavailable(member: Member, project: string, geminiOnly: boolean): string | undefined {
  if (geminiOnly && member === 'citations') return 'the citation check has no Gemini version';
  if (geminiOnly && member === 'scorecard') return 'the scorecard has no Gemini version';
  if (member === 'citations' && !sourcesFile(project)) return 'no sources are set up for this article (.academic-helper/sources.json)';
  return undefined;
}
export const finished = (state: ReviewState, member: Member, chapter?: string): boolean => [...state.reviewers.values()].some((run) => run.chapter === chapter && run.reviewer === stateName(member) && run.state === 'finished');
/** Argument comments that are in Word and still wait for the author or for revise. */
export const waiting = (state: ReviewState): number => [...state.comments.values()].filter((c) => ['logic', 'flow', 'citations'].includes(c.reviewer)
  && c.kind === 'problem' && c.wordId !== undefined && ['open', 'suggested', 'needs-author'].includes(c.status)).length;

export type Choice = { round: RoundName | null; members: Member[]; notRun: { reviewer: string; why: string }[]; why: string };
export function chooseReviewers(state: ReviewState, project: string, asked: { round?: RoundName; only?: Member; geminiOnly: boolean }): Choice {
  const notRun: Choice['notRun'] = [];
  const available = (set: readonly Member[]): Member[] => set.filter((member) => {
    const why = unavailable(member, project, asked.geminiOnly);
    if (why) notRun.push({ reviewer: member, why });
    return !why;
  });
  // after a failure only what did not finish runs again; a round that finished whole runs whole
  const rest = (set: Member[]): Member[] => { const open = set.filter((member) => !finished(state, member)); return open.length && open.length < set.length ? open : set; };
  if (asked.only) {
    const round = (SUBSTANCE as readonly string[]).includes(asked.only) ? 'substance' : 'language';
    return { round, members: available([asked.only]), notRun, why: `only the ${DISPLAY[asked.only]} reviewer was asked for` };
  }
  if (asked.round) {
    const sets = asked.round === 'all' ? [SUBSTANCE, LANGUAGE] : [asked.round === 'substance' ? SUBSTANCE : LANGUAGE];
    const members = rest(available(sets.flat()));
    return { round: asked.round, members, notRun, why: `the ${asked.round} round was asked for` };
  }
  const substance = available(SUBSTANCE);
  if (substance.some((member) => !finished(state, member))) return { round: 'substance', members: rest(substance), notRun, why: 'no round was named, and the argument round (logic, flow, citations, scorecard) has not finished yet' };
  const open = waiting(state);
  if (open) return { round: null, members: [], notRun, why: `no round was named, and ${open} comment(s) from the argument round still wait. Answer them in Word and run /academic-writer:write revise first, or ask for --round language now.` };
  const language = [...LANGUAGE];
  if (language.some((member) => !finished(state, member))) return { round: 'language', members: rest(language), notRun: [], why: 'no round was named, and the comments of the argument round are settled, so the language round runs' };
  return { round: null, members: [], notRun: [], why: 'both rounds have run. Name one to run it again: --round substance or --round language.' };
}

// ---------------------------------------------------------------- prepare

const pad = (n: number): string => String(n).padStart(2, '0');
export const RUN_ID = /^review-\d{8}-\d{6}-[0-9a-f]{4}$/u;
export const newRun = (): string => `review-${new Date().toISOString().replace(/[-:]/gu, '').replace('T', '-').slice(0, 15)}-${randomBytes(2).toString('hex')}`;

/** The paragraphs with a claim to check: body prose that is not a heading, the title, a quotation or the bibliography. */
export function auditable(paragraphs: Paragraph[]): Paragraph[] {
  return sectionsOf(paragraphs).flatMap((section) => section.targets).filter((item) => item.part === 'body' && item.heading === null && !/^title$/iu.test(item.style));
}
export function auditBatch(rows: Paragraph[], article: Paragraph[]): string {
  const safe = (text: string): string => text.replace(/</gu, '‹');
  const note = (part: string): string => article.filter((item) => item.part === part).map((item) => item.text.trim()).join(' ');
  return rows.map((item) => `PARAGRAPH_INDEX: ${item.p}\nPARAGRAPH_ID: audit_p_${item.p}\n<PARAGRAPH_TEXT>\n${safe(item.text)}\n${(item.notes ?? []).map((part) => `[footnote] ${safe(note(part))}\n`).join('')}</PARAGRAPH_TEXT>\n`).join('\n');
}

/** What an auditor is told: file paths and ids only, never a paragraph. */
export function auditPrompt(project: string, run: string, unit: string, file: string): string {
  return `unitId: ${unit}\nrunId: ${run}\nThe batch of paragraphs (PARAGRAPH_INDEX, PARAGRAPH_ID and quarantined PARAGRAPH_TEXT blocks) is in this file: ${file}\nThe citation registry: ${sourcesFile(project) ?? 'none (this article has no source list)'}\ntools: the integrations enabled in ${join(project, '.academic-helper', 'profile.md')}`;
}

function scorePrompt(dump: string, project: string): string {
  const root = pluginRoot();
  const references = join(root, 'skills', 'write', 'references');
  let language = 'hebrew';
  const profile = join(project, '.academic-helper', 'profile.md');
  if (existsSync(profile)) language = /^targetLanguage:\s*(\S+)/mu.exec(readText(profile))?.[1]?.toLowerCase() ?? language;
  const pick = (path: (name: string) => string): string => existsSync(path(language)) ? path(language) : path('hebrew');
  return [
    `Scorecard (dimensions and criteria): ${join(references, 'scorecard.json')}`,
    `Article, one JSON object per line: ${dump}`,
    `The author's profile and style fingerprint: ${profile}`,
    `Linking words: ${pick((name) => join(root, `words-${name}.md`))}`,
    `Academic terminology: ${pick((name) => join(references, `academic-terminology-${name}.md`))}`,
  ].join('\n');
}

export const retryOf = (answer: string): string => answer.replace(/\.txt$/u, '.retry.txt');
const sectionWords = (round: Round): number => round.book ? thresholds.review.bookSectionWords : thresholds.review.sectionWords;
function auditBatches(article: Paragraph[]): Paragraph[][] {
  const rows = auditable(article); const size = thresholds.review.auditParagraphs;
  return Array.from({ length: Math.ceil(rows.length / size) }, (_, i) => rows.slice(i * size, (i + 1) * size));
}
/** The agents of one reviewer: what each reads, by the names of the files `prepare` wrote, and where its answer goes. The same text always gives the same agents. */
function partsOf(store: Store, round: Round, member: Member, article: Paragraph[]): Part[] {
  const folder = roundFolder(store); const dump = join(folder, 'article.jsonl');
  const agent = `academic-writer:${member}-reviewer`;
  const part = (name: string, who: string, prompt: string): Part => { const answer = join(folder, 'answers', `${name}.txt`); return { agent: who, prompt, answer, retry: retryOf(answer) }; };
  if (member === 'logic' || member === 'flow') return article.some((item) => item.text.trim()) ? [part(member, agent, `The article: ${dump}`)] : [];
  if (member === 'scorecard') return [part(member, 'academic-writer:article-scorer', scorePrompt(dump, store.project))];
  if (member === 'citations') return auditBatches(article).map((batch, index) => {
    const n = pad(index + 1);
    return { ...part(`citations-${n}`, 'academic-writer:auditor', auditPrompt(store.project, round.run, `review-${round.book ? `${round.book.id}-` : ''}${n}`, join(folder, `audit-${n}.txt`))), indexes: batch.map((item) => item.p) };
  });
  return sectionsOf(article, sectionWords(round)).map((_, index) => {
    const n = pad(index + 1); const rules = join(folder, 'style-rules.md'); const words = join(folder, `unknown-${n}.txt`);
    return part(`${member}-${n}`, agent, [`The section to review: ${join(folder, `section-${n}.jsonl`)}`, ...(existsSync(rules) ? [`The author's style rules: ${rules}`] : []),
      ...(member === 'proofread' && existsSync(words) ? [`The unknown words: ${words}`] : [])].join('\n'));
  });
}

/** `aw review prepare`: first which Word file is the article, when that is not certain. */
export function startReview(store: Store, asked: { round?: RoundName; only?: Member; geminiOnly: boolean; take?: Take }): ReviewPlan | WordChoice {
  return settleWord(store, asked.take, 'review') ?? prepare(store, asked);
}
/** What a book asks of one chapter: who reads it, under which run, and which of the file's paragraphs are the chapter. */
export type ChapterRound = { run: string; choice: Choice; part: BookPart; rows: (article: Paragraph[]) => Paragraph[] };
/** Keeps in the store why a reviewer was left out. One that finished before stays finished. */
function recordNotRun(store: Store, state: ReviewState, notRun: Choice['notRun']): void {
  for (const { reviewer, why } of notRun) {
    const name = stateName(reviewer as Member);
    const last = [...state.reviewers.values()].find((run) => run.reviewer === name && run.chapter === store.chapter);
    if (last?.state !== 'finished' && last?.reason !== why) markReviewer(store, { reviewer: name, ...ofChapter(store), state: 'failed', reason: why });
  }
}
export type ReviewPlan = {
  run: string; round: RoundName | null; why: string; word: string; created: boolean; agents: { reviewer: string; agent: string; prompt: string; answer: string }[];
  gemini: string[]; notRun: Choice['notRun']; checks: number; more: string; warnings?: string[];
};
export function prepare(store: Store, asked: { round?: RoundName; only?: Member; geminiOnly: boolean; book?: ChapterRound }): ReviewPlan {
  const folder = roundFolder(store);
  const before = loadRound(store);
  const word = currentWord(store);
  const synced = sync(store, word.path);
  const { read } = synced; const { book } = asked;
  const paragraphs = book ? book.rows(synced.paragraphs) : synced.paragraphs;
  const state = loadState(store);
  const choice = book?.choice ?? chooseReviewers(state, store.project, asked);
  const shown = relative(store.project, word.path).replace(/\\/gu, '/');
  const foreign = foreignVoice(store.project, dataDir());
  const warnings = [...(word.warning ? [word.warning] : []), ...(read.warnings ?? []), ...strayCopies(store), ...(foreign ? [`Style rules were not used: ${foreign}.`] : [])];
  const plan: ReviewPlan = { run: '', round: choice.round, why: choice.why, word: shown, created: word.created, agents: [], gemini: [], notRun: choice.notRun, checks: 0, more: '', ...(warnings.length ? { warnings } : {}) };
  recordNotRun(store, state, choice.notRun);
  if (!choice.members.length) return plan;

  // the record of the last round goes only when the new one takes its place: it says which comments nobody judged
  for (const name of existsSync(folder) ? readdirSync(folder) : []) if (name !== basename(roundFile(store))) remove(join(folder, name));
  const run = book ? book.run : asked.geminiOnly && before?.geminiOnly && Object.entries(before.reviewers).some(([member]) => !finished(state, member as Member)) ? before.run : newRun();
  plan.run = run;
  const dump = join(folder, 'article.jsonl');
  writeText(dump, dumpLines(paragraphs));
  const carried = (ids: string[] | undefined, keep: (c: StoredComment) => boolean = () => true): string[] => (ids ?? []).filter((id) => { const c = state.comments.get(id); return c !== undefined && keep(c); });
  const round: Round = {
    v: 1, run, ...(book ? { book: book.part } : {}), round: choice.round, geminiOnly: asked.geminiOnly, word: shown, dump, reviewers: {}, notRun: choice.notRun,
    unchecked: carried(before?.unchecked, (c) => c.status === 'open'), gemini: carried(before?.gemini), checks: carried(before?.checks), refused: {}, chat: [],
    ...(before?.rejectedBefore?.length ? { rejectedBefore: before.rejectedBefore } : {}),
  };
  startRunOnce(run, flowOf(round), store.project);
  emit(run, flowOf(round), 'step_start', { step: 'prepare' }, store.project);

  const filled = paragraphs.filter((item) => item.text.trim());
  const sections = sectionsOf(paragraphs, sectionWords(round));
  const rulesSource = ownVoiceFile(store.project, dataDir(), 'rules.md');
  const rules = join(folder, 'style-rules.md');
  if (rulesSource) writeText(rules, readText(rulesSource));
  const unknown = choice.members.includes('proofread') && !asked.geminiOnly && hebrewShare(filled.map((item) => item.text).join('\n')) ? unknownWords(paragraphs) : [];
  sections.forEach((section, index) => {
    const own = new Set(section.targets);
    writeText(join(folder, `section-${pad(index + 1)}.jsonl`), dumpLines(section.shown.map((item) => own.has(item) ? item : { ...item, context: true })));
    const here = new Set(section.targets.map((item) => `${item.part}\n${item.p}`));
    const words = [...new Set(unknown.filter((item) => here.has(`${item.part}\n${item.p}`)).map((item) => item.word))];
    if (words.length) writeText(join(folder, `unknown-${pad(index + 1)}.txt`), `${words.join('\n')}\n`);
  });

  for (const member of choice.members) {
    if (member === 'citations' && !asked.geminiOnly) auditBatches(paragraphs).forEach((batch, index) => writeText(join(folder, `audit-${pad(index + 1)}.txt`), auditBatch(batch, paragraphs)));
    if (asked.geminiOnly) plan.gemini.push(member);
    round.reviewers[member] = { engine: asked.geminiOnly ? 'gemini' : 'claude', parts: asked.geminiOnly ? [] : partsOf(store, round, member, paragraphs) };
    markReviewer(store, { reviewer: stateName(member), ...ofChapter(store), state: 'started' });
  }

  // what code finds by itself goes in with the language reviewers it belongs to; it costs nothing
  const language = choice.members.filter((member) => member === 'hebrew' || member === 'proofread') as string[];
  if (language.length) {
    const found = runChecks(paragraphs).filter((comment) => language.includes(comment.reviewer));
    const { added } = addReviewed(store, round, found, textsOf(paragraphs));
    plan.checks = added.length;
    round.checks.push(...added);
    if (!asked.geminiOnly) round.unchecked.push(...added);
  }
  saveRound(store, round);
  emit(run, flowOf(round), 'step_end', { step: 'prepare' }, store.project);
  emit(run, flowOf(round), 'step_start', { step: 'review' }, store.project);
  for (const [member, entry] of Object.entries(round.reviewers)) for (const item of entry.parts) plan.agents.push({ reviewer: member, agent: item.agent, prompt: item.prompt, answer: item.answer });
  plan.more = asked.geminiOnly ? 'Run "aw review gemini" for this article, then "aw review build".' : 'Spawn the agents, at most six at a time, save each answer exactly as returned to its "answer" path, then run "aw review collect".';
  return plan;
}

// ---------------------------------------------------------------- collect: the agents' answers

/** The JSON of an agent's answer, fenced or bare; undefined when it is no JSON (a plain line says the agent could not read). */
export function parseAnswer(text: string): unknown {
  const fenced = /```(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n?```/u.exec(text);
  try { return JSON.parse((fenced?.[1] ?? text).trim()) as unknown; } catch { return undefined; }
}
const firstSentence = (text: string): string => (/^[\s\S]*?[.!?…׃](?=\s|$)/u.exec(text)?.[0] ?? text).trim();
/** The issues of an auditor's feedback: it numbers them 1. 2. 3. */
export function issuesOf(feedback: string): string[] {
  const starts: { at: number; from: number }[] = [];
  let next = 1;
  for (const match of feedback.matchAll(/(?:^|\s)(\d{1,2})\.(?=\s)/gu)) {
    if (Number(match[1]) !== next) continue;
    starts.push({ at: match.index, from: match.index + match[0].length });
    next += 1;
  }
  return starts.length ? starts.map((start, i) => feedback.slice(start.from, starts[i + 1]?.at).trim()) : [feedback.trim()];
}
/** The words of the paragraph an issue quotes, the longest first. */
export function quotedIn(issue: string, text: string): string | undefined {
  const claim = issue.split(/\s[—–]\s|\s-\s/u)[0]!.trim().replace(/^["“״«\[]|["”״»\].]+$/gu, '');
  const inside = [...issue.matchAll(/"([^\n]+?)"(?=$|[\s.,;:)—–-])|“([^”]+)”|«([^»]+)»/gu)].map((m) => m[1] ?? m[2] ?? m[3] ?? '');
  return [claim, ...inside.sort((a, b) => b.length - a.length)].map((found) => found.replace(/\[\^[^\]]*\]/gu, '').trim()).find((found) => found.length >= 4 && text.includes(found));
}
export function citationCategory(issue: string): string {
  const rules: [RegExp, string][] = [[/no footnote|source for/iu, 'missing-citation'], [/metadata_mismatch|title mismatch/iu, 'metadata-mismatch'], [/textual anchor/iu, 'missing-anchor'], [/page/iu, 'page-mismatch'], [/misquot|quotation/iu, 'quote-mismatch'], [/unverified|unavailable|could not/iu, 'unverified']];
  return rules.find(([pattern]) => pattern.test(issue))?.[1] ?? 'unsupported-by-source';
}

/** src/agents/auditor.md's verdicts for one batch as citations comments; undefined when the batch is not answered whole. */
export function auditComments(answer: unknown, indexes: number[], paragraphs: Paragraph[]): { comments: NewComment[]; tagged: number } | undefined {
  const results = isRecord(answer) && Array.isArray(answer.results) ? answer.results.filter(isRecord) : undefined;
  if (!results || results.length !== indexes.length || !indexes.every((p) => results.filter((row) => row.paragraphIndex === p && ['PASS', 'FAIL', 'PARTIAL'].includes(String(row.verdict))).length === 1)) return undefined;
  const comments: NewComment[] = []; let tagged = 0;
  for (const row of results) {
    if (row.verdict === 'PASS') { if (String(row.taggedText ?? '').includes('[NEEDS REVIEW')) tagged += 1; continue; }
    const text = paragraphs.find((item) => item.part === 'body' && item.p === row.paragraphIndex)!.text;
    for (const issue of issuesOf(String(row.feedback ?? '') || 'The citation check did not pass this paragraph.')) {
      comments.push({ reviewer: 'citations', kind: 'problem', category: citationCategory(issue), severity: row.verdict === 'FAIL' ? 'high' : 'medium', part: 'body', p: Number(row.paragraphIndex), quote: quotedIn(issue, text) ?? firstSentence(text), occurrence: 1, body: issue });
    }
  }
  return { comments, tagged };
}

type Score = { id: string; name: string; score: number; finding: string };
export type Scorecard = { scores: Score[]; total: number; max: number; grade: string; passed: boolean; comments: NewComment[]; chat: string[] };
/** The scorer's answer: every dimension of scorecard.json scored; a finding becomes a comment only where it quotes the text. */
export function scorecardComments(answer: unknown, paragraphs: Paragraph[]): Scorecard | undefined {
  const card = JSON.parse(readText(join(pluginRoot(), 'skills', 'write', 'references', 'scorecard.json'))) as { dimensions: { id: string; name: string }[]; scoring: { totalMax: number; grades: { label: string; min: number }[] } };
  if (!isRecord(answer) || !Array.isArray(answer.scores)) return undefined;
  const given = answer.scores.filter(isRecord);
  const scores: Score[] = [];
  for (const { id, name } of card.dimensions) {
    const row = given.find((item) => item.id === id);
    if (!row || typeof row.score !== 'number' || row.score < 0 || row.score > 10) return undefined;
    scores.push({ id, name, score: row.score, finding: String(row.finding ?? '') });
  }
  const total = scores.reduce((sum, item) => sum + item.score, 0);
  const comments: NewComment[] = []; const chat: string[] = [];
  for (const item of Array.isArray(answer.findings) ? answer.findings.filter(isRecord) : []) {
    const finding = String(item.finding ?? '').trim();
    const to = SCORE_COMMENT[String(item.dimension)];
    if (!finding) continue;
    const quote = typeof item.quote === 'string' ? item.quote.trim() : '';
    const holds = quote ? paragraphs.filter((row) => row.text.includes(quote)) : [];
    const inBody = holds.filter((row) => row.part === 'body');
    // paragraph numbers start again in every note, so a number without its part is one of the body
    const paragraph = holds.find((row) => row.part === (item.part ?? 'body') && row.p === item.p)
      ?? (holds.length === 1 ? holds[0] : inBody.length === 1 && (item.part ?? 'body') === 'body' ? inBody[0] : undefined);
    if (to && paragraph) comments.push({ ...to, kind: 'problem', severity: 'medium', part: paragraph.part, p: paragraph.p, quote, occurrence: 1, body: finding });
    else chat.push(finding);
  }
  return { scores, total, max: card.scoring.totalMax, grade: [...card.scoring.grades].sort((a, b) => b.min - a.min).find((row) => total >= row.min)?.label ?? '', passed: total >= thresholds.selfReview.passThreshold, comments, chat };
}

const ofChapter = (store: Store): { chapter?: string } => store.chapter === undefined ? {} : { chapter: store.chapter };
type Retry = { reviewer: string; agent: string; prompt: string; answer: string };
export type Collected = { reviewers: Record<string, { state: string; added: number; refused: number; reason?: string }>; failed: string[]; retry: Retry[]; scorecard?: object };
export function collect(store: Store, options: { retry?: boolean } = {}): Collected {
  const round = needRound(store);
  const paragraphs = dumpFile(round.dump);
  const texts = textsOf(paragraphs);
  const reviewers: Record<string, { state: string; added: number; refused: number; reason?: string }> = {};
  const retry: Retry[] = [];
  let scorecard: Omit<Scorecard, 'comments'> | undefined;
  for (const [name, entry] of Object.entries(round.reviewers) as [Member, Entry][]) {
    if (entry.engine !== 'claude') continue;
    const result = { state: 'finished', added: 0, refused: 0 } as { state: string; added: number; refused: number; reason?: string };
    let answered = 0;
    let waiting = 0; // refused comments that were not answered again
    const refusedFile = (part: Entry['parts'][number]): string => part.answer.replace(/\.txt$/u, '.refused.json');
    const refusedOf = (part: Entry['parts'][number]): number => { const list = options.retry && existsSync(refusedFile(part)) ? parseAnswer(readText(refusedFile(part))) : undefined; return Array.isArray(list) ? list.length : 0; };
    for (const part of entry.parts) {
      const path = options.retry ? part.retry : part.answer;
      if (options.retry && !existsSync(path)) { waiting += refusedOf(part); continue; }
      const answer = existsSync(path) ? parseAnswer(readText(path)) : undefined;
      let values: unknown[] | undefined;
      if (name === 'citations') {
        const found = auditComments(answer, part.indexes ?? [], paragraphs);
        values = found?.comments;
        if (found?.tagged) round.chat.push(`${found.tagged} paragraph(s) passed the citation check with a "needs review" note on a source detail; see the answer files in ${roundFolder(store)}.`);
      } else if (name === 'scorecard') {
        const found = scorecardComments(answer, paragraphs);
        values = found?.comments;
        if (found) { const { comments: _comments, ...card } = found; scorecard = card; round.chat.push(...card.chat.map((line) => `Scorecard: ${line}`)); writeJson(join(roundFolder(store), 'scorecard.json'), card); }
      } else values = Array.isArray(answer) ? answer : isRecord(answer) && Array.isArray(answer.comments) ? answer.comments : undefined;
      if (!values) {
        waiting += refusedOf(part);
        result.state = 'failed';
        result.reason = existsSync(path) ? 'its answer was not the expected list' : 'no answer was saved';
        continue;
      }
      answered += 1;
      const added = addReviewed(store, round, values, texts, name === 'scorecard' ? undefined : name);
      result.added += added.added.length;
      result.refused += added.refused.length;
      round.unchecked.push(...added.added);
      if (!options.retry) remove(refusedFile(part));
      if (added.refused.length && !options.retry && name !== 'citations' && name !== 'scorecard') {
        const file = refusedFile(part);
        writeJson(file, added.refused.map((item) => ({ reason: item.message, comment: values![item.index] })));
        retry.push({ reviewer: name, agent: part.agent, prompt: `${part.prompt}\nSome comments of your earlier answer could not be placed. They are listed with the reason in: ${file}\nReturn only corrected versions of those comments, in the same format, and leave out one you cannot correct.`, answer: part.retry });
      }
    }
    if (options.retry) { if (answered) reviewers[name] = result; }
    else {
      reviewers[name] = result;
      markReviewer(store, { reviewer: stateName(name), ...ofChapter(store), state: result.state === 'failed' ? 'failed' : 'finished', ...(result.reason ? { reason: result.reason } : {}) });
    }
    if (!options.retry || answered) {
      if (result.refused + waiting) round.refused[name] = result.refused + waiting; else delete round.refused[name];
    }
  }
  round.chat = [...new Set(round.chat)];
  saveRound(store, round);
  if (!options.retry) emit(round.run, flowOf(round), 'step_end', { step: 'review' }, store.project);
  const failed = Object.entries(reviewers).filter(([, item]) => item.state === 'failed').map(([name]) => name);
  return { reviewers, failed, retry, ...(scorecard ? { scorecard: { scores: scorecard.scores, total: scorecard.total, max: scorecard.max, grade: scorecard.grade, passed: scorecard.passed, notInWord: scorecard.chat } } : {}) };
}
export const dumpFile = (path: string): Paragraph[] => readText(path).split('\n').filter((line) => line.trim()).map((line) => JSON.parse(line) as Paragraph);

// ---------------------------------------------------------------- the Gemini-only reviewers

export async function gemini(store: Store): Promise<{ reviewers: Record<string, { state: string; added: number; doubted: number; refused: number; reason?: string }>; incomplete: boolean }> {
  const round = needRound(store);
  const paragraphs = dumpFile(round.dump);
  const texts = textsOf(paragraphs);
  const reviewers: Awaited<ReturnType<typeof gemini>>['reviewers'] = {};
  let incomplete = false;
  for (const [name, entry] of Object.entries(round.reviewers) as [Member, Entry][]) {
    if (entry.engine !== 'gemini') continue;
    try {
      const result = await runLane({ lane: name as Lane, paragraphs, runId: round.run, sectionWords: sectionWords(round) });
      // a doubt names a comment by its place in the list; the store knows it by the id of the same comment
      const ids = result.comments.map((comment) => { const checked = checkComment(comment, texts); return 'id' in checked ? checked.id : undefined; });
      const added = addReviewed(store, round, result.comments, texts, name);
      const inStore = new Set([...added.added, ...added.unchanged]);
      const doubts = result.doubts.flatMap((doubt) => { const id = ids[doubt.index]; return id && inStore.has(id) ? [{ id, verdict: 'doubt' as const, reason: doubt.reason }] : []; });
      if (doubts.length) markVerdicts(store, doubts);
      round.gemini.push(...added.added);
      const refused = added.refused.length + Object.values(result.refused).reduce((sum, n) => sum + n, 0);
      if (refused) round.refused[name] = refused;
      if (result.incomplete) incomplete = true;
      reviewers[name] = { state: result.incomplete ? 'failed' : 'finished', added: added.added.length, doubted: doubts.length, refused, ...(result.incomplete ? { reason: 'the dollar limit was reached' } : {}) };
    } catch (error) {
      incomplete = true;
      const message = error instanceof Error ? error.message : 'unknown failure';
      reviewers[name] = { state: 'failed', added: 0, doubted: 0, refused: 0, reason: message.includes('CAP_REACHED') ? 'the dollar limit was reached' : message };
    }
    const done = reviewers[name]!;
    markReviewer(store, { reviewer: name as Reviewer, ...ofChapter(store), state: done.state === 'failed' ? 'failed' : 'finished', ...(done.reason ? { reason: done.reason.slice(0, 200) } : {}) });
    saveRound(store, round);
  }
  emit(round.run, flowOf(round), 'step_end', { step: 'review' }, store.project);
  return { reviewers, incomplete };
}

// ---------------------------------------------------------------- the second reader

const checkerAnswer = (store: Store): string => join(roundFolder(store), 'answers', 'checker.txt');

export type CheckerPlan = { needed: false } | { needed: true; comments: number; agent: string; prompt: string; answer: string };
/** The comments as the second reader gets them; `place` may give a place another number, when several files are read as one. */
export function forChecker(c: StoredComment, place: <T extends { part: string; p: number | null; file?: string }>(at: T) => { part: string; p: number | null } = ({ part, p }) => ({ part, p })): object {
  const { id, reviewer, kind, category, severity, quote, occurrence, body, replacement, secondQuote } = c;
  return {
    id, reviewer, kind, category, severity, ...place({ part: c.part, p: c.p }), quote, occurrence, body, ...(replacement === undefined ? {} : { replacement }),
    ...(secondQuote ? { secondQuote: { ...place(secondQuote), quote: secondQuote.quote } } : {}),
  };
}
export function checkerInput(store: Store): CheckerPlan {
  const round = needRound(store);
  const state = loadState(store);
  const comments = round.unchecked.flatMap((id) => { const c = state.comments.get(id); return c && c.status === 'open' ? [c] : []; });
  if (!comments.length) return { needed: false };
  const file = join(roundFolder(store), 'checker-comments.json');
  writeJson(file, comments.map((c) => forChecker(c)));
  remove(checkerAnswer(store));
  emit(round.run, flowOf(round), 'step_start', { step: 'check' }, store.project);
  return { needed: true, comments: comments.length, agent: 'academic-writer:comment-checker', prompt: `The article: ${round.dump}\nThe comments: ${file}`, answer: checkerAnswer(store) };
}

type Verdicts = { asked: string[]; verdicts: { id: string; verdict: 'keep' | 'doubt'; reason: string }[] };
/** The second reader's verdicts, one for every comment it was given, or an error and nothing is marked. */
export function readVerdicts(file: string, answerPath: string): Verdicts {
  if (!existsSync(file)) throw fail('the second reader has nothing to apply: run "aw review checker" first');
  const asked = (JSON.parse(readText(file)) as { id: string }[]).map((item) => item.id);
  if (!existsSync(answerPath)) throw fail(`no answer of the second reader was saved to ${answerPath}`);
  const answer = parseAnswer(readText(answerPath));
  const problems = answer === undefined ? ['not JSON'] : shapeProblems('checkerVerdicts', answer);
  if (problems.length) throw fail(`the second reader's answer is not a list of verdicts (${problems.slice(0, 3).join('; ')}). Nothing was marked.`);
  const { verdicts } = answer as { verdicts: { id: string; verdict: 'keep' | 'doubt'; reason: string }[] };
  const missing = asked.filter((id) => !verdicts.some((row) => row.id === id));
  if (missing.length) throw fail(`the second reader gave no verdict for ${missing.length} comment(s): ${missing.slice(0, 10).join(', ')}. Nothing was marked; ask it again.`);
  return { asked, verdicts: verdicts.filter((row) => asked.includes(row.id)) };
}
export function checkerApply(store: Store): { kept: number; doubted: number } {
  const round = needRound(store);
  const { asked, verdicts } = readVerdicts(join(roundFolder(store), 'checker-comments.json'), checkerAnswer(store));
  const result = markVerdicts(store, verdicts);
  round.unchecked = round.unchecked.filter((id) => !asked.includes(id));
  saveRound(store, round);
  emit(round.run, flowOf(round), 'step_end', { step: 'check' }, store.project);
  return { kept: result.kept.length, doubted: result.doubted.length };
}

// ---------------------------------------------------------------- build the Word file

const keyOf = (part: string, p: number): string => `${part}#${p}`;
/** The reviewers whose small problems are read in the report and never go into Word. */
const reportOnly = (reviewer: string): boolean => (thresholds.review.lowInReportOnly as string[]).includes(reviewer);
/** What goes into the new file, and what stays in the report: every low-severity problem of a `lowInReportOnly` reviewer, and the others' over the cap of their section. */
export function selectForWord(state: Pick<ReviewState, 'comments'>, paragraphs: Paragraph[], unchecked: Set<string>): { take: StoredComment[]; held: StoredComment[]; waiting: StoredComment[] } {
  const section = new Map<string, number>();
  sectionsOf(paragraphs).forEach((item, index) => { for (const row of item.targets) section.set(keyOf(row.part, row.p), index); });
  const low = (c: StoredComment): boolean => c.kind === 'problem' && c.severity === 'low';
  const where = (c: StoredComment): number => section.get(keyOf(c.part, c.p ?? -1)) ?? -1;
  const used = new Map<number, number>();
  for (const c of state.comments.values()) if (c.reviewer !== 'author' && c.wordId !== undefined && low(c)) used.set(where(c), (used.get(where(c)) ?? 0) + 1);
  const fresh = [...state.comments.values()].filter((c) => c.reviewer !== 'author' && c.wordId === undefined && !c.revisionIds?.length && c.status === 'open')
    .sort((a, b) => (a.part === b.part ? (a.p ?? 0) - (b.p ?? 0) : a.part === 'body' ? -1 : b.part === 'body' ? 1 : a.part.localeCompare(b.part)));
  const take: StoredComment[] = []; const held: StoredComment[] = []; const notJudged: StoredComment[] = [];
  for (const c of fresh) {
    if (unchecked.has(c.id)) { notJudged.push(c); continue; }
    if (low(c) && reportOnly(c.reviewer)) { held.push(c); continue; }
    if (!writable(c)) continue; // its words were taken out or changed by another suggestion that waits in Word
    if (low(c)) {
      const count = used.get(where(c)) ?? 0;
      if (count >= thresholds.review.lowPerSection) { held.push(c); continue; }
      used.set(where(c), count + 1);
    }
    take.push(c);
  }
  return { take, held, waiting: notJudged };
}

function authorOf(c: StoredComment, round: Round): string {
  const by = round.gemini.includes(c.id) ? 'Gemini' : round.checks.includes(c.id) ? 'automatic check' : 'Claude';
  return `${DISPLAY[c.reviewer] ?? c.reviewer} (${by})`;
}
function applyInput(take: StoredComment[], round: Round): object {
  const spot = (c: StoredComment): object => ({ id: c.id, author: authorOf(c, round), part: c.part, p: c.p, quote: c.quote, occurrence: c.occurrence });
  return {
    v: 1,
    suggestions: take.filter((c) => c.replacement !== undefined).map((c) => ({ ...spot(c), replacement: c.replacement })),
    comments: take.map((c) => ({ ...spot(c), body: c.body, ...(c.secondQuote ? { secondQuote: { part: c.secondQuote.part, p: c.secondQuote.p, quote: c.secondQuote.quote } } : {}) })),
    replies: [], resolved: [],
  };
}

type Skipped = ApplyResult['skipped'][number];
/** Where a comment of a reviewer is now. Every one is in exactly one of these. */
const BUCKETS = ['inWord', 'doubted', 'held', 'unchecked', 'rejectedBefore', 'moved', 'skipped'] as const;
type Bucket = typeof BUCKETS[number];
/** Comments of the store by where they are, which together are all of them, and `refused`: what a reviewer wrote and the store did not take. */
type Counts = Record<Bucket | 'refused', number>;
function sorted(state: ReviewState, held: StoredComment[], notJudged: StoredComment[], round: Round): Record<Bucket, StoredComment[]> {
  const ids = (list: StoredComment[] | undefined): Set<string> => new Set(list?.map((c) => c.id));
  const [small, waits, rejected] = [ids(held), ids(notJudged), ids(round.rejectedBefore)];
  const bucketOf = (c: StoredComment): Bucket => c.wordId !== undefined || c.revisionIds?.length ? 'inWord' : c.status === 'doubted' ? 'doubted'
    : small.has(c.id) && c.status === 'open' ? 'held' : c.status === 'open' && waits.has(c.id) && wordsStand(c) ? 'unchecked' : rejected.has(c.id) ? 'rejectedBefore' : c.status === 'orphaned' || !wordsStand(c) ? 'moved' : 'skipped';
  const out = Object.fromEntries(BUCKETS.map((name) => [name, []])) as unknown as Record<Bucket, StoredComment[]>;
  for (const c of state.comments.values()) if (c.reviewer !== 'author') out[bucketOf(c)].push(c);
  return out;
}
function countsBy(where: Record<Bucket, StoredComment[]>, round: Round): Record<string, Counts> {
  const counts: Record<string, Counts> = {};
  const of = (name: string): Counts => counts[name] ??= { ...Object.fromEntries(BUCKETS.map((bucket) => [bucket, 0])), refused: 0 } as Counts;
  for (const member of Object.keys(round.reviewers)) if (member !== 'scorecard') of(member);
  for (const bucket of BUCKETS) for (const c of where[bucket]) of(c.reviewer)[bucket] += 1;
  for (const [name, n] of Object.entries(round.refused)) of(name).refused += n;
  return counts;
}

function didNotRun(state: ReviewState, round: Round, chapter?: string): { reviewer: string; why: string }[] {
  const failed = (Object.keys(round.reviewers) as Member[]).flatMap((member) => {
    const run = [...state.reviewers.values()].find((item) => item.chapter === chapter && item.reviewer === stateName(member));
    return run && run.state !== 'finished' ? [{ reviewer: member as string, why: `${chapter === undefined ? '' : `chapter "${round.book?.title ?? ''}": `}${run.reason ?? 'it did not finish'}` }] : [];
  });
  return failed;
}

function report(store: Store, round: Round, counts: Record<string, Counts>, state: ReviewState, where: Record<Bucket, StoredComment[]>, skipped: Skipped[], missing: { reviewer: string; why: string }[]): string {
  const file = join(store.folder, 'report.md');
  const line = (c: StoredComment): string => `- ${DISPLAY[c.reviewer] ?? c.reviewer}, ${c.part !== 'body' ? c.part : c.p === null ? 'no paragraph' : `paragraph ${c.p + 1}`}, "${wordsOf(c)}": ${c.body}${c.replacement === undefined ? '' : ` (suggested: "${c.replacement}")`}`;
  const block = (title: string, rows: string[]): string => rows.length ? `\n## ${title}\n\n${rows.join('\n')}\n` : '';
  const told = new Set(skipped.map((item) => item.id));
  writeText(file, `# Review report\n\nWord file: ${round.word}\n`
    + block('Comments per reviewer', Object.entries(counts).map(([name, n]) => `- ${DISPLAY[name] ?? name}: ${n.inWord} in Word, ${n.doubted} doubted, ${n.held} low left here, ${n.unchecked} not checked, ${n.rejectedBefore} rejected before, ${n.moved} whose words changed, ${n.skipped} not written${n.refused ? `; besides these, ${n.refused} that quoted no place in the text and were not kept` : ''}`))
    + block('Did not run', missing.map((item) => `- ${DISPLAY[item.reviewer] ?? item.reviewer}: ${item.why}`))
    + block('Doubted by the second reader (not in Word)', where.doubted.map((c) => `${line(c)}\n  Why doubted: ${c.reason ?? ''}`))
    + block(`Small points (not in Word): all of those from the ${thresholds.review.lowInReportOnly.map((name) => DISPLAY[name] ?? name).join(' and ')} reviewers, and from the others those beyond the limit for a section`, where.held.map(line))
    + block('Not checked yet by the second reader (not in Word)', where.unchecked.map(line))
    + block('Rejected before: you already said no to this change (not in Word)', (round.rejectedBefore ?? []).map(line))
    + block('Could not be written into Word', [...skipped.map((item) => { const c = state.comments.get(item.id); return `- ${item.what} (${item.reason}${item.detail ? `: ${item.detail}` : ''})${c ? `\n  ${line(c).slice(2)}` : ''}`; }), ...where.skipped.filter((c) => !told.has(c.id)).map(line)])
    + block('Comments whose words are no longer in the text, or were changed by another suggestion (not in Word)', where.moved.map(line))
    + block('Notes that quote no passage', round.chat.map((text) => `- ${text}`)));
  return file;
}

export const REPORT_ONLY = `Small points from the ${thresholds.review.lowInReportOnly.map((name) => DISPLAY[name] ?? name).join(' and ')} reviewers are listed in the report only, not in the Word file.`;
function summary(word: string, wrote: boolean, counts: Record<string, Counts>, missing: { reviewer: string; why: string }[], reportFile: string, asText: number): string {
  const lines = ['Comments per reviewer:'];
  for (const [name, n] of Object.entries(counts)) {
    const extra = [[n.doubted, 'doubted by the second reader'], [n.held, 'small ones left in the report'], [n.unchecked, 'not checked yet'], [n.rejectedBefore, 'you already said no to'], [n.moved, 'whose words are gone or changed, in the report'], [n.skipped, 'could not be written']].filter(([count]) => count).map(([count, what]) => `${count} ${what}`);
    lines.push(`- ${DISPLAY[name] ?? name}: ${n.inWord} in the Word file${extra.length ? ` (${extra.join(', ')})` : ''}`);
  }
  if (Object.entries(counts).some(([name, n]) => n.held > 0 && reportOnly(name))) lines.push(REPORT_ONLY);
  if (asText) lines.push(`Suggestions that could not be written as a tracked change: ${asText}. Their wording is in the comment.`);
  if (missing.length) lines.push('Did not run:', ...missing.map((item) => `- ${DISPLAY[item.reviewer] ?? item.reviewer}: ${item.why}`), 'Run the same command again to run only what did not finish.');
  lines.push(`Word file: ${word}${wrote ? '' : ' (nothing new to add, so no new file was written)'}`, `Report: ${reportFile}`,
    'Next: open the Word file, accept or reject each suggestion, reply to the comments you want to discuss, save and close it, then run /academic-writer:write revise.',
    'No comment does not prove that the argument is sound; it only means that no reviewer saw a problem there.');
  return lines.join('\n');
}

/** Several rounds as one: the chapters of a one-file book go into Word together. What each comment is comes from every round the store has. */
function merged(store: Store, rounds: Round[]): Round {
  const every = allRounds(store);
  const ids = (name: 'unchecked' | 'gemini' | 'checks'): string[] => [...new Set(every.flatMap((round) => round[name]))];
  const refused: Record<string, number> = {};
  for (const round of rounds) for (const [name, n] of Object.entries(round.refused)) refused[name] = (refused[name] ?? 0) + n;
  const rejectedBefore = [...new Map(rounds.flatMap((round) => round.rejectedBefore ?? []).map((c) => [c.id, c])).values()];
  return {
    ...rounds[0]!, reviewers: Object.assign({}, ...rounds.map((round) => round.reviewers)) as Round['reviewers'], refused, chat: [...new Set(rounds.flatMap((round) => round.chat))],
    notRun: [...new Map(rounds.flatMap((round) => round.notRun).map((item) => [item.reviewer, item])).values()],
    unchecked: ids('unchecked'), gemini: ids('gemini'), checks: ids('checks'), ...(rejectedBefore.length ? { rejectedBefore } : {}),
  };
}

export type Built = { wrote: boolean; word: string; counts: Record<string, Counts>; skipped: number; notRun: { reviewer: string; why: string }[]; report: string; message: string };
/** Writes the next Word file. `parts` are the chapters that go into it together, when the store is a whole book. */
export function build(store: Store, parts: Store[] = [store]): Built {
  const rounds = parts.map(needRound);
  const round = merged(store, rounds);
  const word = currentWord(store).path;
  emit(round.run, flowOf(round), 'step_start', { step: 'word' }, store.project);
  const { paragraphs } = sync(store, word);
  const state = loadState(store);
  const { take: chosen, held, waiting: notJudged } = selectForWord(state, paragraphs, new Set(round.unchecked));
  // one that waited here while the author rejected the same change elsewhere
  const again = chosen.filter((c) => c.replacement !== undefined && wasRejected(state, c.id, { part: c.part, p: c.p ?? 0, quote: c.quote, replacement: c.replacement }));
  const take = chosen.filter((c) => !again.includes(c));
  keepRejected(round, again);
  // the reviewers read an earlier file: their comments go where the same words stand now, and the author is told
  const now = relative(store.project, word).replace(/\\/gu, '/');
  const moved = [...new Set(rounds.map((one) => one.word))].filter((read) => read && basename(read).normalize('NFC') !== basename(now).normalize('NFC')).map((read) => `The reviewers read ${read}, and the article is now in ${now}, a newer file. Their comments are placed where the same words stand there; the others are listed in the report. To have the newer text read, run the review again.`);
  let current = word; let wrote = false; let skipped: Skipped[] = [];
  if (take.length) {
    const input = applyInput(take, round);
    const problems = shapeProblems('applyInput', input);
    if (problems.length) throw fail(`the list of changes is not in the expected form: ${problems.slice(0, 3).join('; ')}`);
    const file = join(roundFolder(store), 'apply.json');
    writeJson(file, input);
    const { result, out, record } = applyNext(store, word, file, 'review');
    skipped = result.skipped;
    if (result.wrote) { record((from) => markApplied(store, result, textsOf(dumpArticle(out)), from, textsOf(paragraphs))); current = out; wrote = true; }
  }
  // skipped items of earlier runs stay listed, so nothing drops out of the report
  const earlier = readStoreEvents(store.folder).events.flatMap((event) => event.type === 'marked' ? event.skipped : []);
  const all = [...new Map([...earlier, ...skipped].map((item) => [JSON.stringify(item), item])).values()];
  const after = loadState(store);
  const where = sorted(after, held, notJudged, round);
  const counts = countsBy(where, round);
  const inWord = new Set(where.inWord.map((c) => c.id));
  const asText = new Set(all.filter((item) => item.what === 'suggestion' && inWord.has(item.id) && !after.comments.get(item.id)?.revisionIds?.length).map((item) => item.id)).size;
  const missing = [...rounds.flatMap((one, i) => didNotRun(after, one, parts[i]!.chapter)), ...round.notRun];
  const shown = relative(store.project, current).replace(/\\/gu, '/');
  const reportFile = report(store, { ...round, word: shown }, counts, after, where, all, missing);
  rounds.forEach((one, i) => saveRound(parts[i]!, { ...one, word: shown, ...(again.length ? { rejectedBefore: round.rejectedBefore ?? [] } : {}) }));
  emit(round.run, flowOf(round), 'step_end', { step: 'word' }, store.project);
  // a book ends its own run, after its last chapter
  if (!round.book) emit(round.run, 'review', 'run_end', { exit: 'OK' }, store.project);
  return { wrote, word: shown, counts, skipped: all.length, notRun: missing, report: reportFile, message: [...moved, summary(shown, wrote, counts, missing, reportFile, asText)].join('\n') };
}

// ---------------------------------------------------------------- command line

export const RUN_COMMANDS = ['prepare', 'collect', 'gemini', 'checker', 'build'];
const USAGE = `expected aw review <command> --article <file.docx or file.md>, one of:
  prepare  [--round substance|language|all] [--only ${ALL.join('|')}] [--gemini-only] [--take current|given]
  collect  [--retry]
  gemini
  checker  [--apply]
  build`;

export async function runReviewRunCli(args: string[]): Promise<number> {
  const value = (name: string): string | undefined => {
    const at = args.indexOf(name);
    if (at < 0) return undefined;
    const next = args[at + 1];
    if (!next || next.startsWith('--')) throw fail(`${name} needs a value\n${USAGE}`);
    return next;
  };
  const print = (result: object): void => { process.stdout.write(`${JSON.stringify(result, null, 2)}\n`); };
  try {
    const command = args[0] ?? '';
    if (!RUN_COMMANDS.includes(command)) throw fail(USAGE);
    const article = value('--article');
    if (!article) throw fail(`--article is required\n${USAGE}`);
    const project = projectDir(); dataDir();
    const store = openStore(project, resolve(project, article));
    if (command === 'prepare') {
      const round = value('--round') as RoundName | undefined; const only = value('--only') as Member | undefined;
      if (round && !['substance', 'language', 'all'].includes(round)) throw fail('--round must be substance, language or all');
      if (only && !ALL.includes(only)) throw fail(`--only must be one of ${ALL.join(', ')}`);
      const take = value('--take');
      if (take !== undefined && take !== 'current' && take !== 'given') throw fail('--take must be current or given');
      print(startReview(store, { ...(take ? { take } : {}), ...(round ? { round } : {}), ...(only ? { only } : {}), geminiOnly: args.includes('--gemini-only') }));
    } else if (command === 'collect') print(collect(store, { retry: args.includes('--retry') }));
    else if (command === 'gemini') {
      const result = await gemini(store);
      print(result);
      return result.incomplete ? 4 : 0;
    } else if (command === 'checker') print(args.includes('--apply') ? checkerApply(store) : checkerInput(store));
    else print(build(store));
    return 0;
  } catch (error) {
    const message = error instanceof Error ? error.message : 'ERROR review: unknown failure';
    process.stderr.write(`${message}\n`);
    return message.includes('is open in Word') ? 3 : 2;
  }
}

