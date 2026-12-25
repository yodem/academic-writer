// `aw book prepare|confirm|next|gemini|collect|checker`: the review of a whole book, for `write review --book`.
// `next` says what to do now and is called again after every step: a chapter's reviewers, then the notes of the chapters,
// then their comparison. Every chapter goes through the prepare, collect, checker and build code of an ordinary review
// (review-run.ts). What is done is written down after each step, so a stopped run goes on where it stopped.
// A book in one Word file has one store and gets one new Word file for a round; a folder has a store and a file for each chapter.
// Book text, notes and quotes are data: they go to files in the review folder, never to activity events.
import { existsSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import thresholds from '../../thresholds.json' with { type: 'json' };
import contract from '../../schemas/book-notes.schema.json' with { type: 'json' };
import comments from '../../schemas/review-comment.schema.json' with { type: 'json' };
import { emit, startRunOnce } from './activity.ts';
import { addComments, fileRef, isRefusal, loadState, locate, markVerdicts, splitName, textsOf, type NewComment, type Place, type ReviewState, type Store, type StoredComment } from './comments.ts';
import { around, bookAt, fail, hashOf, keepText, loadBook, look, moveStores, offered, sameText, saveBook, shown, toSaved, type Book, type BookAt, type Chapter, type Look, type Run } from './book-chapters.ts';
import { checkSchema, type JsonSchema } from './library/jsonschema.ts';
import { dataDir, projectDir } from './paths.ts';
import { DISPLAY, LANGUAGE, REPORT_ONLY, SUBSTANCE, auditable, build, checkerApply, checkerInput, collect, currentWord, dumpLines, finished, forChecker, gemini, hebrewShare, loadRound, newRun, parseAnswer, prepare, readText, readVerdicts, remove, retryOf, saveRound, sync, unavailable, waiting, writeJson, writeText, type Built, type Choice, type Collected, type Member, type RoundName } from './review-run.ts';
import { sectionsOf, type Paragraph } from './review.ts';

const settings = thresholds.review;
const schema = contract as unknown as JsonSchema;
const problemsOf = (name: keyof typeof contract.$defs, value: unknown): string[] => checkSchema({ $ref: `#/$defs/${name}` }, value, schema);
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
type Agent = { agent: string; prompt: string; answer: string };

/** One command's view of the book: what was saved, and the chapters as they stand in Word. */
class Work {
  readonly at: BookAt; readonly book: Book; readonly seen: Look; readonly known: boolean;
  private readonly states = new Map<string, ReviewState>();
  private readonly changes = new Map<string, ReturnType<typeof offered>>();
  constructor(at: BookAt, level?: number) {
    this.at = at;
    const saved = loadBook(at.dir);
    this.known = saved !== undefined;
    this.book = saved ?? { v: 1, ordered: false, chapters: [] };
    this.seen = look(at, saved, level);
  }
  /** The chapters under review, in the order of the book. */
  get chapters(): Chapter[] { return this.seen.chapters.filter((chapter) => !chapter.out); }
  chapter(id: string): Chapter { const found = this.chapters.find((one) => one.id === id); if (!found) throw fail('that chapter is no longer in the book'); return found; }
  /** The store as a round of this chapter sees it. */
  storeOf(chapter: Chapter): Store { return this.at.kind === 'file' ? { ...chapter.store, chapter: chapter.id, scope: chapter.id } : chapter.store; }
  state(store: Store): ReviewState { const state = this.states.get(store.folder) ?? loadState(store); this.states.set(store.folder, state); return state; }
  same(chapter: Chapter, hash: string | undefined): boolean {
    const changes = this.changes.get(chapter.store.folder) ?? offered(chapter.store);
    this.changes.set(chapter.store.folder, changes);
    return sameText(this.at.dir, hash, chapter, changes);
  }
  /** Reads back what the author did in Word since the last command, as every review does first. A left-out chapter without its latest copy holds nothing up. */
  sync(): void {
    const files = new Map(this.seen.chapters.filter((chapter) => !(chapter.out && chapter.lost)).map((chapter) => [chapter.store.folder, chapter]));
    for (const chapter of files.values()) {
      currentWord(chapter.store); // refuses when the latest copy is gone: nothing is read from another file in its place
      const { file } = loadState(chapter.store);
      if (file && file.sha256 !== fileRef(chapter.store, chapter.word).sha256) sync(chapter.store, chapter.word, this.at.dir, 'book');
    }
    this.states.clear();
  }
  get stale(): boolean { return !this.known || this.seen.moved || this.seen.added.length > 0 || this.seen.gone.some((chapter) => !chapter.out && !chapter.gone); }
  /** Saves the chapters as they are now. A text that only our own suggestions changed counts as read from here on. */
  save(): void {
    for (const chapter of this.seen.chapters) {
      chapter.read = Object.fromEntries(Object.entries(chapter.read).map(([member, hash]) => [member, hash !== chapter.hash && this.same(chapter, hash) ? keepText(this.at.dir, chapter.rows) : hash]));
      if (chapter.notes && this.same(chapter, chapter.notes.seen)) chapter.notes.seen = keepText(this.at.dir, chapter.rows);
    }
    this.keepChapters();
    saveBook(this.at, this.book);
  }
  /** The list as it is now, and after it the chapters the author took away. */
  keepChapters(): void { this.book.chapters = [...this.seen.chapters.map((chapter) => toSaved(chapter, this.at.dir)), ...this.seen.gone.map((chapter) => ({ ...chapter, gone: true as const }))]; }
  need(): Run { if (!this.book.run) throw fail('nothing was started for this book: run "aw book prepare", show the author the list, and then "aw book confirm"'); return this.book.run; }
}

/** The book as every command finds it. When the author gave files other names, the comments go to the new names first, whatever the command is. */
function openBook(at: BookAt, level?: number): Work {
  const work = new Work(at, level);
  return at.kind === 'folder' && work.known && moveStores(at, work.book, work.seen.chapters) ? new Work(at, level) : work;
}
const AGAIN = 'Run "aw book next".';
/** The step under way speaks of chapters that the author took out since: it is dropped, and this is the sentence for the author. What the step can still do without them stays. */
function dropStep(work: Work, run: Run): string | undefined {
  const { current } = run;
  if (!current) return undefined;
  const left = current.ids.filter((id) => work.chapters.some((chapter) => chapter.id === id));
  if (left.length === current.ids.length) return undefined;
  if (left.length && (current.step === 'notes' || current.collected)) { current.ids = left; return undefined; }
  delete run.current;
  if (current.step === 'compare') { run.compareTried = false; return 'The comparison of the chapters was stopped, because a chapter it was made for is no longer in the review. It starts again with the chapters that are left. Everything that was finished stays.'; }
  const [id] = current.ids; const chapter = work.seen.chapters.find((one) => one.id === id);
  // what nobody judged would never be looked at again: when the chapter comes back, it is read again
  if (chapter && current.step === 'chapter' && unjudged(work.storeOf(chapter))) for (const member of setOf(run.round)) delete chapter.read[member];
  const title = chapter?.title ?? work.book.chapters.find((one) => one.id === id)?.title;
  return `${title === undefined ? 'The chapter that was being read' : `The chapter "${title}"`} is no longer in the review, so ${current.step === 'chapter' ? 'the reading of it' : 'the notes on it'} was stopped. Everything that was finished stays.`;
}

// ---------------------------------------------------------------- what is left

type Due = { chapter: Chapter; members: Member[] };
/** The reviewers each chapter still waits for: they did not finish, or its text changed since they read it. */
function dueChapters(work: Work, set: readonly Member[], geminiOnly: boolean): Due[] {
  return work.chapters.flatMap((chapter) => {
    if (!sectionsOf(chapter.rows).length) return []; // a bibliography
    const store = work.storeOf(chapter);
    const members = set.filter((member) => !unavailable(member, work.at.project, geminiOnly)
      && !(finished(work.state(store), member, store.chapter) && work.same(chapter, chapter.read[member])));
    return members.length ? [{ chapter, members }] : [];
  });
}
const withText = (work: Work): Chapter[] => work.chapters.filter((chapter) => sectionsOf(chapter.rows).length);
const comparisonKey = (chapters: Chapter[]): string => hashOf(chapters.map((chapter) => ({ p: 0, part: 'body', style: '', heading: null, text: `${chapter.id} ${chapter.notes?.made ?? ''}` })));
/** The chapters whose notes are missing or were made from another text, and whether the chapters have to be compared (again). */
function dueComparison(work: Work): { notes: Chapter[]; compare: boolean } {
  const chapters = withText(work);
  if (chapters.length < 2) return { notes: [], compare: false };
  const changed = chapters.filter((chapter) => !chapter.notes || !work.same(chapter, chapter.notes.seen));
  const compare = changed.length > 0 || work.book.comparison?.key !== comparisonKey(chapters);
  // words of a note that one of our own suggestions changed are looked up again only when the notes are needed
  return { notes: compare ? chapters.filter((chapter) => changed.includes(chapter) || !notesNow(work, chapter)) : [], compare };
}

type Chosen = { round: RoundName | null; why: string };
const setOf = (round: RoundName): readonly Member[] => round === 'substance' ? SUBSTANCE : round === 'language' ? LANGUAGE : [...SUBSTANCE, ...LANGUAGE];
function choose(work: Work, asked: { round?: RoundName; geminiOnly: boolean }): Chosen {
  if (asked.round) return { round: asked.round, why: `the ${asked.round} round was asked for` };
  const { run } = work.book;
  if (run && !run.ended) return { round: run.round, why: `the ${run.round} round was started and is not finished` };
  const substance = dueChapters(work, SUBSTANCE, asked.geminiOnly);
  const { compare } = dueComparison(work);
  if (substance.length || compare) {
    const changed = substance.filter(({ chapter }) => Object.keys(chapter.read).some((member) => (SUBSTANCE as readonly string[]).includes(member)));
    return { round: 'substance', why: !substance.length ? 'the chapters were read for the argument, and they have to be compared because they changed or moved'
      : changed.length ? `${changed.length} chapter(s) changed, or were not finished, since they were read for the argument. To go on to the language without reading them again, ask for --round language.`
        : 'the argument round (logic, flow, citations, scorecard) comes first' };
  }
  const open = [...new Map(work.chapters.map((chapter) => [chapter.store.folder, chapter.store])).values()].reduce((sum, store) => sum + waiting(work.state(store)), 0);
  if (open) return { round: null, why: `${open} comment(s) from the argument round still wait. Answer them in Word and run /academic-writer:write revise first, or ask for --round language now.` };
  if (dueChapters(work, LANGUAGE, asked.geminiOnly).length) return { round: 'language', why: 'the comments of the argument round are settled, so the language round runs' };
  return { round: null, why: 'both rounds have run on every chapter, and no chapter changed since.' };
}

/** How many agents the round will start, before it starts them. */
function estimate(work: Work, round: RoundName, geminiOnly: boolean): object {
  const due = dueChapters(work, setOf(round), geminiOnly);
  const perChapter = due.map(({ chapter, members }) => {
    const sections = sectionsOf(chapter.rows, settings.bookSectionWords).length;
    const reviewers = members.reduce((sum, member) => sum + ((LANGUAGE as readonly string[]).includes(member) ? sections
      : member === 'citations' ? Math.ceil(auditable(chapter.rows).length / settings.auditParagraphs) : 1), 0);
    return { n: chapter.n, title: chapter.title, agents: geminiOnly ? 0 : reviewers + 1 }; // and the second reader
  });
  const { notes, compare } = round === 'language' ? { notes: [], compare: false } : dueComparison(work);
  const comparing = compare ? notes.length + 2 : 0;
  const total = perChapter.reduce((sum, row) => sum + row.agents, 0) + comparing;
  const compared = compare ? ` Then ${notes.length} agent(s) take notes on the chapters, and two compare them${geminiOnly ? '; this part always runs on Claude, also with --gemini-only' : ''}.` : '';
  return {
    chapters: due.length, agentsPerChapter: perChapter, notes: notes.length, comparison: compare ? 2 : 0, totalAgents: total, atOnce: settings.agentsAtOnce,
    ...(geminiOnly ? { geminiMaxUsd: thresholds.budget.review.maxUsd } : {}),
    message: geminiOnly
      ? `${due.length} chapter(s) are read by Gemini, for at most ${thresholds.budget.review.maxUsd.toFixed(2)} dollars for the whole book run, paid with your Google key.${compared}`
      : `${due.length} chapter(s) to read, about ${total} agents in all, at most ${settings.agentsAtOnce} at the same time.${compared}`,
  };
}

// ---------------------------------------------------------------- prepare and confirm

type Asked = { round?: RoundName; geminiOnly: boolean; level?: number };
export function prepareBook(at: BookAt, asked: Asked): object {
  const work = openBook(at, asked.level);
  work.sync();
  const { round, why } = choose(work, asked);
  const notRun = round ? setOf(round).flatMap((member) => { const reason = unavailable(member, at.project, asked.geminiOnly); return reason ? [{ reviewer: member, why: reason }] : []; }) : [];
  const { seen } = work; const goneNow = seen.gone.filter((chapter) => !chapter.gone);
  return {
    kind: at.kind, confirmed: !work.stale, started: Boolean(work.book.run && !work.book.run.ended),
    chapters: work.seen.chapters.map((chapter) => ({
      id: chapter.id, n: chapter.n, title: chapter.title, words: chapter.words, word: shown(at.project, chapter.word), ...(chapter.created ? { created: true } : {}), ...(chapter.warning ? { warning: chapter.warning } : {}), ...(chapter.out ? { leftOut: true } : {}),
      ...(work.known && seen.added.includes(chapter) ? { isNew: true } : {}), ...(sectionsOf(chapter.rows).length ? {} : { nothingToRead: true }),
    })),
    ...(goneNow.length ? { gone: goneNow.map((chapter) => chapter.title) } : {}), ...(seen.moved ? { moved: true } : {}),
    ...(seen.opening ? { opening: `The ${seen.opening} words before the first chapter are not read.` } : {}),
    round, why, notRun, ...(round ? { estimate: estimate(work, round, asked.geminiOnly) } : {}),
  };
}

/** The author said yes: the list is saved, and the round starts or goes on. `ids` are the chapters to review, in the order of the book. */
export function confirmBook(at: BookAt, asked: Asked & { ids?: string[] }): object {
  const work = openBook(at, asked.level);
  const { book, seen } = work;
  if (asked.ids) {
    const unknown = asked.ids.filter((id) => !seen.chapters.some((chapter) => chapter.id === id));
    if (unknown.length || new Set(asked.ids).size !== asked.ids.length) throw fail(`--chapters must name chapters of the list, each once${unknown.length ? `; not in the list: ${unknown.join(', ')}` : ''}`);
    const place = (chapter: Chapter): number => { const i = asked.ids!.indexOf(chapter.id); return i < 0 ? seen.chapters.length : i; };
    const order = [...seen.chapters].sort((a, b) => place(a) - place(b));
    if (at.kind === 'folder') { seen.chapters.splice(0, seen.chapters.length, ...order); book.ordered = true; }
    else if (asked.ids.some((id, i) => i > 0 && seen.chapters.findIndex((c) => c.id === id) < seen.chapters.findIndex((c) => c.id === asked.ids![i - 1]))) throw fail('the order of the chapters is their order in the Word file. To change it, move the chapters there.');
    for (const chapter of seen.chapters) if (asked.ids.includes(chapter.id)) delete chapter.out; else chapter.out = true;
  }
  if (!work.chapters.length) throw fail('no chapter is left to review');
  const dropped = book.run && !book.run.ended ? dropStep(work, book.run) : undefined; const say = dropped ? { dropped } : {};
  if (seen.level !== undefined) book.level = seen.level;
  work.save();
  work.sync();
  const { round, why } = choose(work, asked);
  if (!round) return { started: false, why, ...say, chapters: work.chapters.length };
  const going = book.run && !book.run.ended ? book.run : undefined;
  // a chapter whose agents were out goes on only in the same way it was started
  const current = going && going.round === round && going.geminiOnly === asked.geminiOnly ? going.current : undefined;
  book.run = {
    id: going?.id ?? newRun(), round, geminiOnly: asked.geminiOnly, ended: false, tried: [], notesTried: [], compareTried: false, toBuild: going?.toBuild ?? [],
    scores: going?.scores ?? {}, built: going?.built ?? {}, ...(current ? { current } : {}),
  };
  startRunOnce(book.run.id, 'book', at.project);
  saveBook(at, book);
  return { started: true, run: book.run.id, round, why, ...say, chapters: work.chapters.length, more: 'Run "aw book next" and do what it says, until its step is "done" or "stopped".' };
}

// ---------------------------------------------------------------- next

const onlyHere = (chapter: Chapter) => (all: Paragraph[]): Paragraph[] => {
  const mine = new Set(chapter.rows.map((row) => `${row.part}#${row.p}`));
  return all.filter((row) => mine.has(`${row.part}#${row.p}`));
};
const COMPARISON = 'comparison';
const waitingForAnswer = (agents: Agent[]): Agent[] => agents.filter((agent) => !existsSync(agent.answer));
/** Comments of a round that no second reader judged yet. */
const unjudged = (store: Store): boolean => (loadRound(store)?.unchecked ?? []).some((id) => loadState(store).comments.get(id)?.status === 'open');
const stepFile = (at: BookAt, name: string): string => join(at.dir, name);

export function nextStep(at: BookAt, given: string): object {
  const work = openBook(at);
  const { book } = work; const run = work.need();
  if (run.ended) throw fail('this round is finished. To start the next one run "aw book prepare" and "aw book confirm".');
  if (work.stale) throw fail('the chapters are not the ones the author confirmed: some were added, removed or moved. Run "aw book prepare", show the list, and then "aw book confirm".');
  const dropped = dropStep(work, run); const say = dropped ? { dropped } : {};
  work.save();
  const left = (): object => {
    const reading = run.stopped ? [] : dueChapters(work, setOf(run.round), run.geminiOnly).filter(({ chapter }) => !run.tried.includes(chapter.id));
    return { ...say, chaptersLeft: reading.length, ifYouStop: `Everything finished so far is saved. To go on later, run /academic-writer:write review --book "${given}" again: it does only what is left.` };
  };
  const { current } = run;
  if (current && !current.collected) {
    const again = resume(work, run);
    if (again) return { ...again, ...left() };
    // its agents never answered, or the text changed under them: it starts again
    const others = (ids: string[]): string[] => ids.filter((id) => !current.ids.includes(id));
    if (current.step === 'chapter') run.tried = others(run.tried);
    else if (current.step === 'notes') run.notesTried = others(run.notesTried);
    else run.compareTried = false;
    delete run.current;
  } else if (current) {
    // a second reader who failed twice does not hold the book up; what nobody judged stays in the report
    if (current.checks < 2 && (current.step === 'compare' ? toJudge(work).length > 0 : current.step === 'chapter' && unjudged(work.storeOf(work.chapter(current.ids[0]!))))) return { step: 'check', say: 'Run "aw book checker".', ...left() };
    delete run.current;
  }
  saveBook(at, book);
  if (at.kind === 'folder' && run.toBuild.length) {
    // the chapters have a newer Word file now, so everything is read again
    buildNow(work, run);
    return { ...nextStep(at, given), ...say };
  }
  if (!run.stopped) {
    const step = nextChapter(work, run) ?? (run.round === 'language' ? undefined : nextNotes(work, run) ?? nextComparison(work, run));
    if (step) { saveBook(at, book); return { ...step, ...left() }; }
  }
  if (at.kind === 'file') buildNow(work, run);
  const message = finalMessage(work, run, given);
  if (run.stopped) return { step: 'stopped', ...say, message };
  run.ended = true;
  saveBook(at, book);
  emit(run.id, 'book', 'run_end', { exit: 'OK' }, at.project);
  return { step: 'done', ...say, message };
}

/** The step whose agents were out when the run stopped, with the agents that have not answered; undefined when it has to start again. */
function resume(work: Work, run: Run): object | undefined {
  const { step, ids } = run.current!;
  if (ids.some((id) => !work.chapters.some((chapter) => chapter.id === id))) return undefined;
  if (step === 'chapter') {
    const chapter = work.chapter(ids[0]!); const round = loadRound(work.storeOf(chapter));
    if (!round || round.run !== run.id || round.geminiOnly !== run.geminiOnly || Object.keys(round.reviewers).some((member) => chapter.read[member] !== chapter.hash)) return undefined;
    const agents = Object.entries(round.reviewers).flatMap(([reviewer, entry]) => entry.parts.map(({ agent, prompt, answer }) => ({ reviewer, agent, prompt, answer })));
    return chapterStep(chapter, run, waitingForAnswer(agents), Object.keys(round.reviewers), 0);
  }
  if (step === 'notes') {
    const chapters = ids.map((id) => work.chapter(id));
    if (chapters.some((chapter) => !existsSync(noteDump(work, chapter)) || readText(noteDump(work, chapter)) !== dumpLines(chapter.rows))) return undefined;
    return { step: 'notes', agents: waitingForAnswer(chapters.map((chapter) => noteAgent(work, chapter))), say: SAY_AGENTS };
  }
  return undefined; // one agent: it is quicker to ask again than to tell whether a chapter changed
}
const SAY_AGENTS = `Start the agents, at most ${settings.agentsAtOnce} at a time, save each answer exactly as returned to its "answer" path, then run "aw book collect". With no agents left, run "aw book collect" now.`;
function chapterStep(chapter: Chapter, run: Run, agents: object[], reviewers: string[], checks: number): object {
  return {
    step: 'chapter', chapter: { n: chapter.n, title: chapter.title }, ...(run.geminiOnly ? { gemini: reviewers } : { agents }), ...(checks ? { foundByCode: checks } : {}),
    say: run.geminiOnly ? 'Run "aw book gemini".' : SAY_AGENTS,
  };
}
function nextChapter(work: Work, run: Run): object | undefined {
  const { at } = work;
  const due = dueChapters(work, setOf(run.round), run.geminiOnly).find(({ chapter }) => !run.tried.includes(chapter.id));
  if (!due) return undefined;
  const { chapter, members } = due;
  const notRun: Choice['notRun'] = setOf(run.round).flatMap((member) => { const why = unavailable(member, at.project, run.geminiOnly); return why ? [{ reviewer: member, why }] : []; });
  const plan = prepare(work.storeOf(chapter), {
    geminiOnly: run.geminiOnly,
    book: { run: run.id, choice: { round: run.round, members, notRun, why: '' }, part: { id: chapter.id, title: chapter.title }, rows: at.kind === 'file' ? onlyHere(chapter) : (all) => all },
  });
  for (const member of members) chapter.read[member] = keepText(at.dir, chapter.rows);
  run.current = { step: 'chapter', ids: [chapter.id], collected: false, checks: 0 };
  run.tried.push(chapter.id);
  work.keepChapters();
  return chapterStep(chapter, run, plan.agents, plan.gemini, plan.checks);
}

export async function geminiChapter(at: BookAt): Promise<{ result: object; stopped: boolean }> {
  const work = openBook(at); const run = work.need(); const dropped = dropStep(work, run);
  if (dropped) { saveBook(at, work.book); return { result: { dropped, say: AGAIN }, stopped: false }; }
  const { current } = run;
  if (!run.geminiOnly || current?.step !== 'chapter' || current.collected) throw fail('no chapter waits for Gemini: run "aw book next"');
  const result = await gemini(work.storeOf(work.chapter(current.ids[0]!)));
  current.collected = true;
  addToBuild(run, current.ids[0]!);
  if (result.incomplete) run.stopped = [...new Set(Object.values(result.reviewers).flatMap((item) => item.reason ?? []))].join('; ') || 'Gemini did not finish';
  saveBook(at, work.book);
  return { result, stopped: result.incomplete };
}
const addToBuild = (run: Run, id: string): void => { if (!run.toBuild.includes(id)) run.toBuild.push(id); };

// ---------------------------------------------------------------- collect and the second reader

export function collectStep(at: BookAt, options: { retry?: boolean }): object {
  const work = openBook(at); const run = work.need(); const dropped = dropStep(work, run);
  if (dropped) { saveBook(at, work.book); return { dropped, say: AGAIN, retry: [] }; }
  const { current } = run;
  if (!current || (options.retry && !current.collected)) throw fail('no agents are out: run "aw book next"');
  if (current.step === 'chapter' && run.geminiOnly) throw fail('this chapter is read by Gemini: run "aw book gemini"');
  let result: object;
  if (current.step === 'chapter') {
    const chapter = work.chapter(current.ids[0]!);
    const got: Collected & { scorecard?: { total?: number; max?: number; grade?: string } } = collect(work.storeOf(chapter), options);
    if (got.scorecard?.total !== undefined) run.scores[chapter.id] = `${got.scorecard.total}/${got.scorecard.max} (${got.scorecard.grade})`;
    addToBuild(run, chapter.id);
    result = got;
  } else result = current.step === 'notes' ? collectNotes(work, run, options.retry ?? false) : collectComparison(work, run, options.retry ?? false);
  current.collected = true;
  // only the notes are new: which chapters there are, and in what order, is saved when the author confirms it
  for (const saved of work.book.chapters) { const notes = work.seen.chapters.find((one) => one.id === saved.id)?.notes; if (notes) saved.notes = notes; }
  saveBook(at, work.book);
  return result;
}

export function checkerStep(at: BookAt, options: { apply?: boolean }): object {
  const work = openBook(at); const run = work.need(); const dropped = dropStep(work, run);
  if (dropped) { saveBook(at, work.book); return { needed: false, dropped, say: AGAIN }; }
  const { current } = run;
  if (!current?.collected || current.step === 'notes') return { needed: false };
  const store = current.step === 'chapter' ? work.storeOf(work.chapter(current.ids[0]!)) : undefined;
  if (options.apply) return store ? checkerApply(store) : judgeComparison(work);
  const plan = store ? checkerInput(store) : comparisonChecker(work, run);
  current.checks += 1;
  saveBook(at, work.book);
  return plan;
}

// ---------------------------------------------------------------- the notes of a chapter

type NoteKind = keyof typeof contract.$defs.notes.properties;
const KINDS = Object.keys(contract.$defs.notes.properties) as NoteKind[];
type Entry = Place & Record<string, unknown>;
type Notes = Record<NoteKind, Entry[]>;
/** Notes are kept with the place counted inside the chapter, so they stay right when the chapter moves or its notes get other numbers. */
type Kept = Record<NoteKind, (Omit<Entry, 'part' | 'p'> & { row: number })[]>;

const noteDump = (work: Work, chapter: Chapter): string => stepFile(work.at, join('notes', `${chapter.id}.jsonl`));
const noteAnswer = (work: Work, chapter: Chapter): string => stepFile(work.at, join('notes', 'answers', `${chapter.id}.txt`));
const keptFile = (work: Work, chapter: Chapter): string => stepFile(work.at, join('notes', `${chapter.id}.json`));
const noteAgent = (work: Work, chapter: Chapter): Agent => ({ agent: 'academic-writer:book-reader', prompt: `The chapter: ${noteDump(work, chapter)}`, answer: noteAnswer(work, chapter) });

function nextNotes(work: Work, run: Run): object | undefined {
  const due = dueComparison(work).notes.filter((chapter) => !run.notesTried.includes(chapter.id)).slice(0, settings.agentsAtOnce);
  if (!due.length) return undefined;
  for (const chapter of due) {
    writeText(noteDump(work, chapter), dumpLines(chapter.rows));
    for (const file of [noteAnswer(work, chapter), retryOf(noteAnswer(work, chapter))]) remove(file);
  }
  run.current = { step: 'notes', ids: due.map((chapter) => chapter.id), collected: false, checks: 0 };
  run.notesTried.push(...due.map((chapter) => chapter.id));
  emit(run.id, 'book', 'step_start', { step: 'notes' }, work.at.project);
  return { step: 'notes', chapters: due.map((chapter) => chapter.title), agents: due.map((chapter) => noteAgent(work, chapter)), say: SAY_AGENTS };
}

/** The notes with every quote found in the chapter, and the entries whose quote is not there. */
function checkNotes(notes: Notes, rows: Paragraph[]): { good: Notes; bad: { list: string; reason: string; quote: string }[] } {
  const { own } = textsOf(rows); const bad: { list: string; reason: string; quote: string }[] = [];
  const good = Object.fromEntries(KINDS.map((kind) => [kind, notes[kind].flatMap((entry) => {
    const found = locate(own, entry);
    if (isRefusal(found)) { bad.push({ list: kind, reason: found.message, quote: entry.quote }); return []; }
    return [{ ...entry, quote: found.found.quote, occurrence: found.found.occurrence }];
  })])) as Notes;
  return { good, bad };
}

function collectNotes(work: Work, run: Run, retrying: boolean): object {
  const retry: (Agent & { reviewer: string })[] = []; const done: string[] = []; const failed: { chapter: string; reason: string }[] = []; const left: object[] = [];
  for (const id of run.current!.ids) {
    const chapter = work.chapter(id); const agent = noteAgent(work, chapter);
    const path = retrying ? retryOf(agent.answer) : agent.answer;
    if (retrying && !existsSync(path)) continue;
    // the numbers in the answer are those of the text the reader was given
    const read = readText(noteDump(work, chapter)).split('\n').filter(Boolean).map((line) => JSON.parse(line) as Paragraph);
    const answer = existsSync(path) ? parseAnswer(readText(path)) : undefined;
    const problems = answer === undefined ? ['no answer that can be read'] : problemsOf('notes', answer).slice(0, 10);
    const { good, bad } = problems.length ? { good: undefined, bad: [] } : checkNotes(answer as Notes, read);
    // the first answer is kept too when only some quotes were wrong, in case the second never comes
    if (good) {
      const index = new Map(read.map((row, i) => [`${row.part}#${row.p}`, i]));
      const kept = Object.fromEntries(KINDS.map((kind) => [kind, good[kind].map(({ part, p, ...rest }) => ({ ...rest, row: index.get(`${part}#${p}`)! }))])) as unknown as Kept;
      writeJson(keptFile(work, chapter), kept);
      const made = keepText(work.at.dir, read);
      chapter.notes = { made, seen: made };
      done.push(chapter.title);
      if (bad.length && retrying) left.push({ chapter: chapter.title, leftOut: bad.length });
    }
    if (!retrying && existsSync(path) && (bad.length || problems.length)) {
      const file = agent.answer.replace(/\.txt$/u, '.problems.json');
      writeJson(file, { problems: [...problems, ...bad] });
      retry.push({ reviewer: 'notes', ...agent, answer: retryOf(agent.answer), prompt: `${agent.prompt}\nYour earlier notes on this chapter had mistakes, listed in: ${file}\nReturn the whole notes again, in the same format, with these corrected or left out.` });
    } else if (!good) failed.push({ chapter: chapter.title, reason: problems[0]! });
  }
  if (!retrying) emit(run.id, 'book', 'step_end', { step: 'notes' }, work.at.project);
  return { notes: done, failed, retry, ...(left.length ? { quotesNotFound: left } : {}) };
}
/** The notes with the places as they are in the text now; undefined when there are none or a quote is gone. */
function notesNow(work: Work, chapter: Chapter): Notes | undefined {
  const file = keptFile(work, chapter);
  if (!chapter.notes || !existsSync(file)) return undefined;
  const kept = JSON.parse(readFileSync(file, 'utf8')) as Kept; const { own } = textsOf(chapter.rows);
  let lost = false;
  const notes = Object.fromEntries(KINDS.map((kind) => [kind, kept[kind].map(({ row, ...entry }) => {
    const at = chapter.rows[row];
    const place = { ...entry, part: at?.part ?? 'body', p: at?.p ?? -1 } as Entry;
    if (!at || isRefusal(locate(own, place))) lost = true;
    return place;
  })])) as Notes;
  return lost ? undefined : notes;
}

// ---------------------------------------------------------------- the comparison of the chapters

const compareFile = (at: BookAt, name: string): string => stepFile(at, join('comparison', name));
const compareAgent = (at: BookAt): Agent => ({ agent: 'academic-writer:book-reviewer', prompt: `The notes on all chapters: ${compareFile(at, 'notes.json')}`, answer: compareFile(at, join('answers', 'reviewer.txt')) });
const summaryFile = (at: BookAt): string => join(at.folder, 'book-summary.md');
/** Remarks on two chapters that were made before, with what became of them. */
function earlier(work: Work): StoredComment[] {
  const ids = new Set(work.book.comparison?.ids ?? []);
  return [...new Map(work.chapters.map((chapter) => [chapter.store.folder, chapter.store])).values()].flatMap((store) => [...work.state(store).comments.values()].filter((c) => ids.has(c.id)));
}

function nextComparison(work: Work, run: Run): object | undefined {
  const { at } = work;
  const { notes, compare } = dueComparison(work);
  if (!compare || run.compareTried || notes.length) return undefined;
  remove(stepFile(at, 'comparison'));
  const chapters = withText(work).map((chapter) => {
    const text = compareFile(at, `${chapter.id}.jsonl`);
    writeText(text, dumpLines(chapter.rows));
    return { chapter: chapter.id, n: chapter.n, title: chapter.title, words: chapter.words, text, notes: notesNow(work, chapter) };
  });
  writeJson(compareFile(at, 'notes.json'), {
    chapters,
    madeBefore: earlier(work).map((c) => ({ category: c.category, quote: c.quote, secondQuote: c.secondQuote?.quote ?? '', body: c.body, status: c.status, replies: c.replies.map((reply) => reply.body) })),
  });
  run.current = { step: 'compare', ids: chapters.map((chapter) => chapter.chapter), collected: false, checks: 0 };
  run.compareTried = true;
  emit(run.id, 'book', 'step_start', { step: 'compare' }, at.project);
  return { step: 'compare', agents: [compareAgent(at)], say: SAY_AGENTS };
}

type Cross = Omit<NewComment, 'secondQuote'> & { chapter: string; secondQuote: Place & { chapter: string } };
type Refused = { reason: string; comment: unknown };
const FLOW: readonly string[] = comments.$defs.categories.flow.enum;
/** The remarks that can be placed, by the chapter they sit in. */
function placeCross(work: Work, values: unknown[]): { found: Map<Chapter, NewComment[]>; refused: Refused[] } {
  const found = new Map<Chapter, NewComment[]>(); const refused: Refused[] = [];
  const read = (chapter: Chapter): Paragraph[] => readText(compareFile(work.at, `${chapter.id}.jsonl`)).split('\n').filter(Boolean).map((line) => JSON.parse(line) as Paragraph);
  for (const value of values) {
    const refuse = (reason: string): void => { refused.push({ reason, comment: value }); };
    const problems = problemsOf('crossComment', value);
    if (problems.length) { refuse(problems.slice(0, 3).join('; ')); continue; }
    const { chapter: id, secondQuote: { chapter: otherId, ...second }, ...rest } = value as Cross;
    const chapter = withText(work).find((one) => one.id === id); const other = withText(work).find((one) => one.id === otherId);
    if (!chapter || !other) { refuse('there is no chapter with that id'); continue; }
    if (chapter === other) { refuse('both places are in one chapter; the reviewers of the chapter have read it'); continue; }
    if (chapter.n < other.n) { refuse('the comment must sit in the later chapter, and secondQuote in the earlier one'); continue; }
    const at = locate(textsOf(read(chapter)).own, rest); const there = locate(textsOf(read(other)).own, second);
    if (isRefusal(at) || isRefusal(there)) { refuse(isRefusal(at) ? at.message : `second quote: ${(there as { message: string }).message}`); continue; }
    const file = work.at.kind === 'folder' ? { file: shown(work.at.project, other.word) } : {};
    found.set(chapter, [...(found.get(chapter) ?? []), { ...rest, reviewer: FLOW.includes(rest.category) ? 'flow' : 'logic', secondQuote: { ...second, ...file } }]);
  }
  return { found, refused };
}

type Summary = { thesis: string; promises: { chapter: string; promise: string; kept: 'yes' | 'partly' | 'no'; where: string }[]; balance: string; decisions: string[] };
function collectComparison(work: Work, run: Run, retrying: boolean): object {
  const { at, book } = work; const agent = compareAgent(at);
  const path = retrying ? retryOf(agent.answer) : agent.answer;
  const answer = existsSync(path) ? parseAnswer(readText(path)) : undefined;
  const values = isRecord(answer) && Array.isArray(answer.comments) ? answer.comments : undefined;
  const summaryBad = isRecord(answer) ? problemsOf('summary', answer.summary) : ['no answer that can be read'];
  if (!retrying) emit(run.id, 'book', 'step_end', { step: 'compare' }, at.project);
  const summaryNeeded = !retrying || !existsSync(compareFile(at, 'summary.json'));
  if (!values || (summaryNeeded && summaryBad.length)) {
    if (!retrying && existsSync(path)) return { failed: true, retry: [{ reviewer: COMPARISON, ...agent, answer: retryOf(agent.answer), prompt: `${agent.prompt}\nYour earlier answer could not be used: ${summaryBad.slice(0, 3).join('; ') || 'it held no list of comments'}. Return the whole answer again, in the format you were given.` }] };
    // when only the second answer is missing, what the first one gave stands
    return { failed: !existsSync(compareFile(at, 'summary.json')), retry: [] };
  }
  if (summaryNeeded) writeJson(compareFile(at, 'summary.json'), (answer as { summary: Summary }).summary);

  const { found, refused } = placeCross(work, values);
  let added = 0;
  for (const [chapter, list] of found) {
    const texts = at.kind === 'file' ? textsOf(chapter.all) : textsOf(chapter.all, Object.fromEntries(withText(work).filter((one) => one !== chapter).map((one) => [shown(at.project, one.word), one.all])));
    const result = addComments(chapter.store, list, texts);
    refused.push(...result.refused.map((item) => ({ reason: item.message, comment: list[item.index] })));
    added += result.added.length;
    const store = { ...chapter.store, scope: COMPARISON }; const before = loadRound(store);
    saveRound(store, {
      v: 1, run: run.id, book: { id: COMPARISON, title: COMPARISON }, round: null, geminiOnly: false, word: shown(at.project, chapter.word), dump: '', reviewers: {}, notRun: [],
      unchecked: [...new Set([...(before?.unchecked ?? []), ...result.added])], gemini: [], checks: [], refused: {}, chat: [],
    });
    addToBuild(run, at.kind === 'file' ? COMPARISON : chapter.id);
    (book.comparison ??= { key: '', ids: [] }).ids = [...new Set([...book.comparison.ids, ...result.added])];
  }
  // the chapters that were compared, in the order they had: another order is another comparison
  book.comparison = { key: comparisonKey(run.current!.ids.flatMap((id) => withText(work).find((chapter) => chapter.id === id) ?? [])), ids: book.comparison?.ids ?? [] };
  const again = refused.length > 0 && !retrying;
  const file = agent.answer.replace(/\.txt$/u, '.refused.json');
  if (again) writeJson(file, refused);
  writeSummary(work, JSON.parse(readText(compareFile(at, 'summary.json'))) as Summary, refused);
  return {
    added, refused: refused.length, summary: summaryFile(at),
    retry: again ? [{ reviewer: COMPARISON, ...agent, answer: retryOf(agent.answer), prompt: `${agent.prompt}\nSome comments of your earlier answer could not be placed. They are listed with the reason in: ${file}\nAnswer in the same format. In "comments" give only corrected versions of those, and leave out one you cannot correct. Give the same summary again.` }] : [],
  };
}

const comparisonStores = (work: Work): Store[] => [...new Map(work.chapters.map((chapter) => [chapter.store.folder, { ...chapter.store, scope: COMPARISON }])).values()];
/** The other chapter a remark speaks of: the file it names, unless the words are in another one since files changed names. Undefined when the author took it away. */
function otherOf(work: Work, chapter: Chapter, comment: StoredComment): Chapter | undefined {
  const { secondQuote } = comment;
  if (secondQuote?.file === undefined) return chapter;
  const { stem } = splitName(secondQuote.file); const holds = work.seen.chapters.filter((one) => one !== chapter && one.rows.some((row) => row.text.includes(secondQuote.quote)));
  return holds.find((one) => one.stem === stem) ?? holds[0] ?? work.seen.chapters.find((one) => one !== chapter && one.stem === stem);
}
/** The remarks on two chapters that no second reader judged yet. */
function toJudge(work: Work): { chapter: Chapter; comment: StoredComment }[] {
  return comparisonStores(work).flatMap((one) => {
    const { comments: all } = loadState(one);
    return (loadRound(one)?.unchecked ?? []).flatMap((id) => {
      const comment = all.get(id);
      const chapter = comment && work.chapters.find((row) => row.store.folder === one.folder && row.rows.some((item) => item.part === comment.part && item.p === comment.p));
      return comment?.status === 'open' && chapter && otherOf(work, chapter, comment) ? [{ chapter, comment }] : [];
    });
  });
}
/** Several chapter files are read as one article, so the numbers of each start at another thousand. */
function comparisonChecker(work: Work, run: Run): object {
  const { at } = work;
  const open = toJudge(work);
  if (!open.length) return { needed: false };
  const files = at.kind === 'file' ? [work.chapters[0]!] : work.seen.chapters;
  const step = at.kind === 'file' ? 0 : 100_000;
  const moved = <T extends { part: string; p: number | null }>(index: number, row: T): T => {
    const [kind, number] = row.part.split(':');
    return { ...row, part: number === undefined ? row.part : `${kind}:${Number(number) + index * step}`, p: row.part === 'body' && row.p !== null ? row.p + index * step : row.p };
  };
  const indexOf = (chapter: Chapter): number => at.kind === 'file' ? 0 : files.indexOf(chapter);
  const second = (comment: StoredComment, from: Chapter): number => indexOf(otherOf(work, from, comment)!);
  const rows = files.flatMap((chapter, index) => around(chapter.all, open.flatMap(({ chapter: from, comment }) => [
    ...(indexOf(from) === index ? [{ part: comment.part, p: comment.p }] : []), ...(comment.secondQuote && second(comment, from) === index ? [comment.secondQuote] : []),
  ])).map((row) => ({ ...moved(index, row), ...(row.notes ? { notes: row.notes.map((part) => moved(index, { part, p: 0 }).part) } : {}) })));
  const list = compareFile(at, 'checker-comments.json'); const text = compareFile(at, 'passages.jsonl'); const answer = compareFile(at, join('answers', 'checker.txt'));
  writeText(text, dumpLines(rows));
  writeJson(list, open.map(({ chapter, comment }) => forChecker(comment, (place) => moved(place.file === undefined ? indexOf(chapter) : second(comment, chapter), { part: place.part, p: place.p }))));
  remove(answer);
  emit(run.id, 'book', 'step_start', { step: 'check' }, at.project);
  return { needed: true, comments: open.length, agent: 'academic-writer:comment-checker', prompt: `The article: ${text}\nThe comments: ${list}\nThe article is a book: the file holds its headings and the passages around the places the comments speak of, not every chapter whole.`, answer };
}
function judgeComparison(work: Work): object {
  const { asked, verdicts } = readVerdicts(compareFile(work.at, 'checker-comments.json'), compareFile(work.at, join('answers', 'checker.txt')));
  let kept = 0; let doubted = 0;
  for (const one of comparisonStores(work)) {
    const round = loadRound(one);
    if (!round) continue;
    const { comments: all } = loadState(one);
    const result = markVerdicts(one, verdicts.filter((row) => all.has(row.id)));
    kept += result.kept.length; doubted += result.doubted.length;
    saveRound(one, { ...round, unchecked: round.unchecked.filter((id) => !asked.includes(id)) });
  }
  emit(work.need().id, 'book', 'step_end', { step: 'check' }, work.at.project);
  return { kept, doubted };
}

/** The page beside the store, for what no margin can hold. */
function writeSummary(work: Work, summary: Summary, refused: Refused[]): void {
  const hebrew = hebrewShare(work.chapters.flatMap((chapter) => chapter.rows.map((row) => row.text)).join('\n'));
  const say = (he: string, en: string): string => hebrew ? he : en;
  const title = (id: string): string => work.chapters.find((chapter) => chapter.id === id || chapter.title === id)?.title ?? id;
  const kept = { yes: say('קוימה', 'kept'), partly: say('קוימה בחלקה', 'partly kept'), no: say('לא קוימה', 'not kept') };
  const block = (name: string, lines: string[]): string => `\n## ${name}\n\n${(lines.length ? lines : [say('אין.', 'None.')]).join('\n')}\n`;
  writeText(summaryFile(work.at), `# ${say('סיכום לספר', 'The book as a whole')}\n`
    + block(say('מה להכריע קודם', 'What to decide first'), summary.decisions.map((line, i) => `${i + 1}. ${line}`))
    + block(say('התזה במשפט אחד', 'The thesis in one sentence'), [summary.thesis])
    + block(say('הבטחות הפרקים', 'What the chapters promise'), summary.promises.map((row) => `- ${title(row.chapter)}: ${row.promise} (${kept[row.kept]}${row.where ? `: ${row.where}` : ''})`))
    + block(say('איזון', 'Balance'), [summary.balance])
    + (refused.length ? block(say('הערות שלא היה אפשר להניח בטקסט', 'Comments that could not be placed in the text'), refused.map(({ comment }) => isRecord(comment) ? `- "${String(comment.quote ?? '')}": ${String(comment.body ?? '')}` : '-')) : ''));
}

// ---------------------------------------------------------------- Word, and the end of the round

/** Writes what is finished into Word: one new file for a book in one file, one for each finished chapter of a folder. */
function buildNow(work: Work, run: Run): void {
  const { at, book } = work;
  const inRun = (one: Store): boolean => loadRound(one)?.run === run.id;
  const write = (key: string, base: Store, scopes: Store[]): void => {
    const parts = scopes.filter(inRun);
    if (!parts.length) return;
    const built: Built = build(base, parts);
    run.built[key] = { word: built.word, inWord: Object.values(built.counts).reduce((sum, row) => sum + row.inWord, 0), report: built.report, notRun: built.notRun };
  };
  const done = [...run.toBuild];
  if (at.kind === 'file' && done.length) {
    const base = work.chapters[0]!.store;
    write('', base, [...work.seen.chapters.map((chapter) => work.storeOf(chapter)), { ...base, scope: COMPARISON }]);
    run.toBuild = [];
  }
  if (at.kind === 'folder') for (const id of done) {
    // a chapter that was read and then left out still gets its comments
    const chapter = work.seen.chapters.find((one) => one.id === id && !(one.out && one.lost));
    if (chapter) write(id, chapter.store, [chapter.store, { ...chapter.store, scope: COMPARISON }]);
    // after each file, so a file that is open in Word holds up only itself
    run.toBuild = run.toBuild.filter((one) => one !== id);
    saveBook(at, book);
  }
  saveBook(at, book);
}

function finalMessage(work: Work, run: Run, given: string): string {
  const { at } = work; const lines: string[] = [];
  if (run.stopped) lines.push(`The run stopped: ${run.stopped}. Everything finished so far is saved and is in Word.`);
  for (const [id, item] of Object.entries(run.built)) lines.push(`${id ? `${work.seen.chapters.find((chapter) => chapter.id === id)?.title ?? id}: ` : ''}${item.inWord} comment(s) in ${item.word}. Report: ${shown(at.project, item.report)}`);
  lines.push(Object.keys(run.built).length ? REPORT_ONLY : 'Nothing new to add to Word.');
  const scores = Object.entries(run.scores).flatMap(([id, score]) => { const chapter = work.seen.chapters.find((one) => one.id === id); return chapter ? [`- ${chapter.title}: ${score}`] : []; });
  if (scores.length) lines.push('Scorecard of each chapter:', ...scores);
  const missing = [...new Set(Object.values(run.built).flatMap((item) => item.notRun.map(({ reviewer, why }) => `- ${DISPLAY[reviewer] ?? reviewer}: ${why}`)))];
  if (missing.length) lines.push('Did not run:', ...missing);
  const comparison = run.round === 'language' ? { notes: [], compare: false } : dueComparison(work);
  if (comparison.compare) lines.push(comparison.notes.length ? `The chapters are not compared yet, because there are no notes on: ${comparison.notes.map((chapter) => chapter.title).join('; ')}` : 'The chapters are not compared yet.');
  if (run.round !== 'language' && existsSync(summaryFile(at))) lines.push(`The book as a whole (its thesis, promises kept or not, balance, what to decide first): ${shown(at.project, summaryFile(at))}`);
  const rest = dueChapters(work, setOf(run.round), run.geminiOnly).length;
  if (run.stopped || rest || comparison.compare) lines.push(`To do what is left${rest ? ` (${rest} chapter(s))` : ''}, run /academic-writer:write review --book "${given}" again${run.stopped ? ', without --gemini-only to go on with Claude' : ''}. What is finished is not run again.`);
  lines.push(`Next: open ${at.kind === 'file' ? 'the Word file' : 'the chapters'} in Word, accept or reject each suggestion, reply to the comments you want to discuss, save and close, then run /academic-writer:write revise --book "${given}".`,
    'No comment does not prove that the argument is sound; it only means that no reviewer saw a problem there.');
  return lines.join('\n');
}

// ---------------------------------------------------------------- command line

export const BOOK_COMMANDS = ['prepare', 'confirm', 'next', 'gemini', 'collect', 'checker'];
const USAGE = `expected aw book <command> --book <Word file or folder of chapters>, one of:
  prepare  [--round substance|language|all] [--gemini-only] [--level <1-9>]
  confirm  [--chapters <id>,<id>,...] [--round ...] [--gemini-only] [--level <1-9>]
  next
  gemini
  collect  [--retry]
  checker  [--apply]`;

/** Exit codes: 0 done, 2 refused or a bad call, 3 a file is open in Word, 4 Gemini stopped before the end. */
export async function runBookCli(args: string[]): Promise<number> {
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
    if (!BOOK_COMMANDS.includes(command)) throw fail(USAGE);
    const given = value('--book');
    if (!given) throw fail(`--book is required\n${USAGE}`);
    const project = projectDir(); dataDir();
    const at = bookAt(project, resolve(project, given));
    const round = value('--round') as RoundName | undefined; const level = value('--level');
    if (round && !['substance', 'language', 'all'].includes(round)) throw fail('--round must be substance, language or all');
    if (level !== undefined && !/^[1-9]$/u.test(level)) throw fail('--level must be a heading level, 1 to 9');
    const asked: Asked = { ...(round ? { round } : {}), geminiOnly: args.includes('--gemini-only'), ...(level ? { level: Number(level) } : {}) };
    const ids = value('--chapters')?.split(',').map((id) => id.trim()).filter(Boolean);
    if (command === 'prepare') print(prepareBook(at, asked));
    else if (command === 'confirm') print(confirmBook(at, { ...asked, ...(ids ? { ids } : {}) }));
    else if (command === 'next') print(nextStep(at, given));
    else if (command === 'collect') print(collectStep(at, { retry: args.includes('--retry') }));
    else if (command === 'checker') print(checkerStep(at, { apply: args.includes('--apply') }));
    else {
      const { result, stopped } = await geminiChapter(at);
      print(result);
      return stopped ? 4 : 0;
    }
    return 0;
  } catch (error) {
    const message = error instanceof Error ? error.message : 'ERROR book: unknown failure';
    process.stderr.write(`${message}\n`);
    return message.includes('is open in Word') ? 3 : 2;
  }
}
