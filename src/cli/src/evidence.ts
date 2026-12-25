import { createHash, randomUUID } from 'node:crypto';
import { appendWork, runFolderOf } from './work-files.ts';
import { copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { callGemini, fitsInput } from './gemini.ts';
import { appendLedger, AwError } from './ledger.ts';
import { dataDir, projectDir } from './paths.ts';
import { routeFor } from './routing.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };
import { fetchSefaria } from './sefaria.ts';
import { Library } from './library/adapter.ts';
import { shadowModeFrom } from './library/shadow.ts';
import { isPlainId } from './library/backends.ts';
import type { RouteName } from './library/types.ts';
import evidenceSchema from '../../schemas/evidence.schema.json' with { type: 'json' };

type Passage = { id: string; sourceId: string; locator: string; quote: string; gloss: string; relevance: number };
type Source = { id: string; title: string; author: string; role: 'primary' | 'secondary'; isCoreText: boolean };
type ExtractResult = { passages: Passage[] };
type Stubs = { fetchCk: (id: string, route: RouteName) => Promise<string>; fetchSefaria: typeof fetchSefaria; extract: (sourceId: string, text: string, intent: string, runId: string) => Promise<ExtractResult> };
type BuildOptions = { sources: string[]; sefaria?: string[]; intent?: string; runId: string };
/** `done` holds one hash per source already paid for, so that a rerun does not send it again. */
type Incomplete = { note: string; missing: string[]; done: string[] };
type BuildResult = { readVersion?: number; sources: Source[]; passages: Passage[]; incomplete?: Incomplete };
/** Raised when the way a source is read changes: texts cached by an older reader may be cut short. */
const READ_VERSION = 2;
const sourceCache = new Map<string, string>();
const prompt = (min: number, max: number, isCore: boolean): string => [
  'Extract evidence passages from the supplied source for the author thesis. Use only the supplied author intent and source text.',
  'The intent JSON contains the thesis in the author\'s words, the argument moves, the core text id and any must-use passages.',
  `Return between ${min} and ${max} passages that support, complicate, illustrate or contradict the thesis or any of its moves.`,
  isCore ? 'This source IS the author\'s core text: cover it densely. Include every passage that states a position the thesis depends on, every dilemma or argument the author will analyse, and the key definitions.' : 'Prefer passages that bear directly on a move.',
  'Quotes must be exact substrings copied from the source text; never reconstruct, translate, or silently normalize a quote. Keep each quote to one or two sentences.',
  'Include a locator (page/section as given in the text), a concise gloss, and relevance from 0 (tangential) through 3 (central).',
].join(' ');
const extractionSchema = { type: 'object', required: ['passages'], properties: { passages: evidenceSchema.properties.passages }, additionalProperties: false };
const stubState: { value?: Partial<Stubs> } = {};

export function __stubs(stubs: Partial<Stubs>): void { stubState.value = stubs; }

// Passage ids are assigned by code: <source prefix>-<hash of the normalized quote>. Model-chosen ids changed on
// every rebuild (breaking outlines that cite them) and collided across sources ("pass-1"); live rehearsal 2026-09-23.
export function stablePassageId(sourceId: string, quote: string): string {
  const prefix = sourceId.replace(/^sefaria:/u, 's-').replace(/[^\p{L}\p{N}-]/gu, '').slice(0, 8);
  return `${prefix}-${createHash('sha256').update(normalize(quote)).digest('hex').slice(0, 8)}`;
}

function normalize(value: string): string { return value.normalize('NFC').replace(/\s+/gu, ' ').trim(); }
// The source cache is keyed by route: the same Trove id read through PageIndex is different text (other page
// breaks, other layout), so the two must never share an entry. The read version keeps out older, possibly cut, texts.
export function cacheKeyFor(route: RouteName, id: string): string { return `${route === 'trove' ? id : `${route}~${id}`}~r${READ_VERSION}`; }
function cachePath(id: string, text: string): string {
  const digest = createHash('sha256').update(text).digest('hex');
  const directory = join(dataDir(), 'sources', `${encodeURIComponent(id)}@${digest}`);
  mkdirSync(directory, { recursive: true });
  writeFileSync(join(directory, 'text.md'), text, 'utf8');
  return join(directory, 'text.md');
}
function cachedText(id: string): string | undefined {
  const root = join(dataDir(), 'sources');
  if (!existsSync(root)) return undefined;
  const prefix = `${encodeURIComponent(id)}@`;
  const entry = readdirSync(root).find((name) => name.startsWith(prefix));
  if (!entry) return undefined;
  const path = join(root, entry, 'text.md');
  return existsSync(path) ? readFileSync(path, 'utf8') : undefined;
}
// `trove items get/read` output opens with the book title as a bold line and an Author section.
export function ckMetadata(text: string): { title?: string; author?: string } {
  const head = text.slice(0, 4000);
  const title = head.match(/\*\*([^*\n]{2,200})\*\*/u)?.[1]?.trim();
  const authorBlock = head.split(/^#+\s*(?:מחבר|Author)[^\n]*$/imu)[1];
  const author = authorBlock?.match(/^\s*[-*]\s+([^·(\n]+)/mu)?.[1]?.trim();
  return { title, author };
}

// The title heuristic lives with the Trove backend; re-exported for the callers that import it from here.
export { titleFromToc } from './library/backends.ts';

// A whole-book read through the library adapter (Trove or PageIndex, whichever answers this project), as a
// title line and one banner per page.
async function fetchViaLibrary(library: Library, id: string, runId: string): Promise<string> {
  const output = await library.read({ source: id, all: true, op: 'get', run: runId });
  const body = output.pages.map((page) => `── Page ${page.trove_page} ──\n${page.text}`).join('\n\n');
  return output.title ? `**${output.title}**\n\n${body}` : body;
}
async function titleViaLibrary(library: Library, id: string): Promise<string | undefined> {
  try {
    const route = library.config.primary;
    const { book } = await library.resolveBook(route, id);
    return await library.backend(route).title(book);
  } catch { return undefined; }
}
const BANNER_LINE = /^── Page \d+ ──$/u;
function extractionRequest(sourceId: string, text: string, intent: string, isCore: boolean): { step: 'evidence.extract'; system: string; parts: string[]; responseSchema: object } {
  const target = (thresholds.evidence.passagesPerSource as Record<'core' | 'other', { min: number; max: number }>)[isCore ? 'core' : 'other'];
  return { step: 'evidence.extract', system: prompt(target.min, target.max, isCore), parts: [`Author intent (thesis and must-use passages):\n${intent}`, `Source ${sourceId}:\n${text}`], responseSchema: extractionSchema };
}
/** The source in pieces that each fit one request: cut between pages, and inside a page only when it alone is too big (each piece keeps the page's banner). */
async function splitForInput(text: string, fits: (piece: string) => Promise<boolean>): Promise<string[]> {
  if (await fits(text)) return [text];
  const halves = async (units: string[], banner: string): Promise<string[]> => {
    const joined = `${banner}${units.join('')}`;
    if (await fits(joined)) return [joined];
    if (units.length > 1) {
      const middle = Math.ceil(units.length / 2);
      return [...await halves(units.slice(0, middle), banner), ...await halves(units.slice(middle), banner)];
    }
    const lines = (units[0] ?? '').split(/(?<=\n)/u);
    const head = BANNER_LINE.test((lines[0] ?? '').trimEnd()) ? lines.shift() ?? '' : '';
    if (lines.length < 2 && !head) throw new AwError('ERROR', 'evidence.extract', 'one line of a source is over the input limit (evidence.maxInputTokens in thresholds.json)');
    return halves(lines, `${banner}${head}`);
  };
  return halves(text.split(/(?=^── Page \d+ ──$)/mu), '');
}
async function extract(sourceId: string, text: string, intent: string, runId: string, isCore = false): Promise<ExtractResult> {
  if (stubState.value?.extract) return stubState.value.extract(sourceId, text, intent, runId);
  const result = await callGemini({ ...extractionRequest(sourceId, text, intent, isCore), runId });
  if (typeof result.json !== 'object' || result.json === null || !Array.isArray((result.json as { passages?: unknown }).passages)) {
    throw new Error('ERROR evidence.extract: missing passages');
  }
  return { passages: (result.json as { passages: Passage[] }).passages };
}
function event(runId: string, record: Passage, reason: string): void {
  appendWork(join(runFolderOf(projectDir(), runId), 'events.jsonl'), `${JSON.stringify({ type: 'evidence.quote_dropped', passageId: record.id, sourceId: record.sourceId, reason })}\n`);
}

export async function buildEvidence(options: BuildOptions): Promise<BuildResult> {
  dataDir();
  projectDir();
  // A source id ends up in command lines the auditor and the library run: refuse anything but a plain id before any command runs.
  for (const id of options.sources) {
    if (!isPlainId(id)) throw new Error(`ERROR evidence.build: source id ${JSON.stringify(id)} is not a plain id (letters, digits and . _ # : - only); remove it from the source list`);
  }
  const intent = options.intent ? readFileSync(options.intent, 'utf8') : '';
  // The author's intent decides the core text and primary sources (live rehearsal 2026-09-23: every
  // Trove source defaulted to secondary / not-core, and titles were raw ids).
  const intentJson = (() => { try { return JSON.parse(intent) as { coreTextSourceId?: string; primarySources?: string[] }; } catch { return {}; } })();
  const intentCore = intentJson.coreTextSourceId ?? '';
  const primaryIds = new Set(intentJson.primarySources ?? []);
  // One adapter for every lookup: with route=both the other route runs as a quiet shadow, and every read is a ledger row.
  const library = new Library(projectDir(), process.env, { shadow: shadowModeFrom(process.env) });
  const route = library.config.primary;
  const tasks = [
    ...options.sources.map(async (id) => {
      const key = cacheKeyFor(route, id);
      const cached = sourceCache.get(key) ?? cachedText(key);
      const text = cached ?? await (stubState.value?.fetchCk ? stubState.value.fetchCk(id, route) : fetchViaLibrary(library, id, options.runId));
      sourceCache.set(key, text);
      cachePath(key, text);
      const meta = ckMetadata(text);
      const tocTitle = stubState.value?.fetchCk ? undefined : await titleViaLibrary(library, id);
      const isCoreText = id === intentCore;
      return { id, key, title: tocTitle ?? meta.title ?? id, author: meta.author ?? '', role: (isCoreText || primaryIds.has(id) ? 'primary' : 'secondary') as 'primary' | 'secondary', isCoreText, text };
    }),
    ...(options.sefaria ?? []).map(async (reference) => {
      const id = `sefaria:${reference}`;
      const cached = cachedText(id);
      const result = cached === undefined ? await (stubState.value?.fetchSefaria ?? fetchSefaria)(reference) : { title: reference, author: '', text: cached };
      cachePath(id, result.text);
      return { id, key: id, title: result.title, author: result.author, role: 'primary' as const, isCoreText: id === intentCore, text: result.text };
    }),
  ];
  const fetched = await Promise.all(tasks);
  const previousPath = join(projectDir(), '.academic-helper', 'evidence.json');
  let previous: BuildResult | undefined;
  if (existsSync(previousPath)) {
    try { previous = JSON.parse(readFileSync(previousPath, 'utf8')) as BuildResult; } catch { /* unreadable previous file: overwrite */ }
  }
  // Only a build that the limit cut short leaves this list; a complete build extracts every source again.
  const earlier: unknown = previous?.incomplete?.done;
  // anything but a list of hashes is no record of what was paid for: build again
  const paid = new Set<string>(Array.isArray(earlier) && earlier.every((entry) => typeof entry === 'string') ? earlier : []);
  const hashOf = (source: (typeof fetched)[number], text: string): string => createHash('sha256').update(JSON.stringify([source.id, text, intent, source.isCoreText])).digest('hex');
  const done: string[] = [...paid];
  const missing = new Set<string>();
  let limit = '';
  // One job per piece of a source: a source over the input limit is sent in several, and each is paid for and kept on its own.
  const jobs: Array<{ source: (typeof fetched)[number]; text: string }> = [];
  for (const source of fetched) {
    const fits = (piece: string): Promise<boolean> => fitsInput(extractionRequest(source.id, piece, intent, source.isCoreText), thresholds.evidence.maxInputTokens);
    for (const text of await splitForInput(source.text, fits)) jobs.push({ source, text });
  }
  const extracted: Array<{ source: (typeof fetched)[number]; result: ExtractResult }> = [];
  let next = 0;
  const concurrency = routeFor('evidence.extract').concurrency;
  if (concurrency < 1) throw new Error('ERROR evidence.extract: configured concurrency must be positive');
  await Promise.all(Array.from({ length: Math.min(concurrency, jobs.length) }, async () => {
    while (next < jobs.length) {
      const index = next;
      next += 1;
      const job = jobs[index];
      if (!job) continue;
      const { source, text } = job;
      const hash = hashOf(source, text);
      if (paid.has(hash)) continue; // its passages are merged from the previous file below
      try {
        extracted[index] = { source, result: await extract(source.id, text, intent, options.runId, source.isCoreText) };
        done.push(hash);
      } catch (error) {
        // the dollar limit: the other pieces are paid for, so go on and write them
        if (!(error instanceof AwError && error.code === 'CAP_REACHED')) throw error;
        limit = error.message;
        missing.add(source.id);
      }
    }
  }));
  const sources: Source[] = fetched.map(({ text: _text, key: _key, ...source }) => source);
  const passages: Passage[] = [];
  for (const { source, result } of extracted.filter(Boolean)) {
    const cachedText = sourceCache.get(source.key) ?? source.text;
    for (const passage of result.passages) {
      // An empty quote "occurs" in every text; reject it before the verbatim check.
      if (!normalize(passage.quote) || !normalize(cachedText).includes(normalize(passage.quote))) { event(options.runId, passage, 'quote_not_verbatim'); continue; }
      const id = stablePassageId(source.id, passage.quote);
      if (passages.some((p) => p.id === id)) continue; // same quote extracted twice
      passages.push({ ...passage, id, relevance: passage.relevance });
    }
  }
  // Rebuilds MERGE into the existing evidence.json: extraction varies run to run, and an outline cites
  // passage ids, so dropping a previously extracted (still verbatim) passage would orphan outline refs
  // (live rehearsal 2026-09-23: 7 of the outline's passages were not re-extracted).
  if (previous) {
    try {
      const texts = new Map(fetched.map((f) => [f.id, normalize(sourceCache.get(f.key) ?? f.text)]));
      for (const p of previous.passages ?? []) {
        if (passages.some((q) => q.id === p.id)) continue;
        const text = texts.get(p.sourceId);
        if (text === undefined || text.includes(normalize(p.quote))) passages.push(p); // keep unless now non-verbatim
      }
      for (const src of previous.sources ?? []) if (!sources.some((x) => x.id === src.id)) sources.push(src);
    } catch { /* unreadable previous file: overwrite */ }
  }
  const output: BuildResult = { readVersion: READ_VERSION, sources, passages };
  if (missing.size) {
    const note = `The evidence is incomplete: extraction did not finish for ${[...missing].join(', ')}${limit ? ` (${limit})` : ''}. Run the command again to extract them; the sources already done are not sent again.`;
    output.incomplete = { note, missing: [...missing], done };
    process.stderr.write(`${note}\n`);
  }
  const target = join(projectDir(), '.academic-helper', 'evidence.json');
  mkdirSync(join(projectDir(), '.academic-helper'), { recursive: true });
  // The new file takes the old one's place only when it is whole; the old one is kept beside it for a rollback. A file
  // the limit cut short is not kept there: it would push out the last complete one.
  const temporary = `${target}.${randomUUID()}.tmp`; // its own name: two builds at once must not take each other's file
  writeFileSync(temporary, `${JSON.stringify(output, null, 2)}\n`, 'utf8');
  if (previous && !previous.incomplete) copyFileSync(target, join(projectDir(), '.academic-helper', 'evidence.previous.json'));
  renameSync(temporary, target);
  appendLedger({ run_id: options.runId, step: 'evidence.build', provider: 'code', model: 'code', input_tokens: 0, output_tokens: 0, cost_usd: 0, latency_ms: 0, exit: output.incomplete ? 'CAP_REACHED' : 'OK', same_family: false });
  return output;
}
