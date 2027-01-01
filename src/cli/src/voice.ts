import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join, resolve, basename } from 'node:path';
import { execFileSync } from 'node:child_process';
import { dataDir as configuredDataDir, projectDir } from './paths.ts';
import { allowedEnv } from './library/backends.ts';
import { callGemini } from './gemini.ts';
import { AwError, Budget } from './ledger.ts';
import { troveRead } from './library/trove-read.ts';
import { STORE_FILES, TAKEN_OUT, draftVoiceBook, readVoiceBook, type Form, type Store } from './voice-book.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };

let dataOverride: string | undefined;
export function __setDataDir(path: string): void { dataOverride = resolve(path); }
function store(): string { return join(dataOverride ?? configuredDataDir(), 'voice'); }
type Exemplar = { id: string; source: string; text: string };
type Pair = { before: string; after: string; source?: string };
export function appendVoicePair(pair: Pair, dataRoot?: string): void {
  const dir = join(dataRoot ?? dataOverride ?? configuredDataDir(), 'voice');
  mkdirSync(dir, { recursive: true });
  appendFileSync(join(dir, 'pairs.jsonl'), `${JSON.stringify(pair)}\n`, 'utf8');
}
export function writeVoiceStyleWords(value: unknown, dataRoot?: string): void {
  const dir = join(dataRoot ?? dataOverride ?? configuredDataDir(), 'voice');
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, 'style-words.json'), JSON.stringify(value, null, 2), 'utf8');
}
function readJsonl<T>(path: string): T[] { if (!existsSync(path)) return []; return readFileSync(path, 'utf8').split(/\r?\n/).filter(Boolean).map(line => JSON.parse(line) as T); }
function sha(content: string): string { return createHash('sha256').update(content).digest('hex'); }
function refreshVersion(dir: string): string {
  const profilePath = join(dir, 'profile.json');
  const profile = JSON.parse(readFileSync(profilePath, 'utf8')) as Record<string, unknown>;
  const { voiceVersion: _derived, ...texts } = profile;
  const version = sha([JSON.stringify(texts), ...STORE_FILES.slice(1).map(name => existsSync(join(dir, name)) ? readFileSync(join(dir, name), 'utf8') : '')].join('\n'));
  profile.voiceVersion = version;
  writeFileSync(profilePath, JSON.stringify(profile, null, 2));
  return version;
}
function paragraphs(text: string): string[] { return text.split(/\n\s*\n/).map(p => p.replace(/^#+\s*/, '').trim()).filter(Boolean); }
export async function voiceBundle(options: { n: number; pairs: number; runId: string }): Promise<{ exemplars: Exemplar[]; pairs: Pair[]; path: string }> {
  const dir = store();
  if (!existsSync(join(dir, 'profile.json'))) throw new AwError('ERROR', 'voice.bundle', 'exit 3 no voice store — run: aw voice pull (or /academic-writer:setup voice)');
  const all = readJsonl<Exemplar>(join(dir, 'exemplars.jsonl'));
  const chosen: Exemplar[] = [];
  const sources = new Set<string>();
  const perSource = thresholds.voice.bundle.maxPerSource;
  let seed = Number.parseInt(sha(options.runId).slice(0, 8), 16) || 1;
  while (all.length && chosen.length < options.n) {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    const index = seed % all.length;
    const item = all.splice(index, 1)[0];
    const sourceCount = chosen.filter(exemplar => exemplar.source === item?.source).length;
    if (!item || sources.has(item.source) && sourceCount >= perSource) continue;
    sources.add(item.source); chosen.push(item);
  }
  const pairs = readJsonl<Pair>(join(dir, 'pairs.jsonl')).slice(-options.pairs);
  const out = join(dir, `bundle-${sha(options.runId).slice(0, 12)}.json`);
  writeFileSync(out, JSON.stringify({ exemplars: chosen, pairs, rules: readFileSync(join(dir, 'rules.md'), 'utf8'), styleWords: JSON.parse(readFileSync(join(dir, 'style-words.json'), 'utf8')) }, null, 2));
  return { exemplars: chosen, pairs, path: out };
}
export function voiceMigrate(from: string): string {
  const dir = store(); mkdirSync(dir, { recursive: true });
  const source = resolve(from);
  // A first-time author has no legacy voice file; start an empty store they fill with exemplars.
  const authorPath = join(source, 'AUTHOR_VOICE.md');
  const author = existsSync(authorPath) ? readFileSync(authorPath, 'utf8') : '';
  const fingerprintPath = join(source, '.voice', 'fingerprint.md');
  const exemplarsPath = join(source, '.academic-helper', 'voice-exemplars.md');
  const fingerprint = existsSync(fingerprintPath) ? readFileSync(fingerprintPath, 'utf8') : '';
  const rawExemplars = existsSync(exemplarsPath) ? readFileSync(exemplarsPath, 'utf8') : '';
  const version = sha(author + fingerprint + rawExemplars);
  writeFileSync(join(dir, 'profile.json'), JSON.stringify({ schemaVersion: 1, voiceVersion: version, authorVoice: author, fingerprint }, null, 2));
  const rows = paragraphs(rawExemplars).filter(p => p !== '# Voice exemplars').map((text, index) => ({ id: `migrated-${index + 1}`, source: `migration-${index + 1}`, text }));
  writeFileSync(join(dir, 'exemplars.jsonl'), rows.map(r => JSON.stringify(r)).join('\n') + (rows.length ? '\n' : ''));
  if (!existsSync(join(dir, 'pairs.jsonl'))) writeFileSync(join(dir, 'pairs.jsonl'), '');
  if (!existsSync(join(dir, 'style-words.json'))) writeFileSync(join(dir, 'style-words.json'), JSON.stringify({ banned: [], capped: [], filler: [] }, null, 2));
  if (!existsSync(join(dir, 'rules.md'))) writeFileSync(join(dir, 'rules.md'), author.split('\n').slice(0, thresholds.voice.bundle.maxRuleLines).join('\n'));
  return dir;
}
export function voiceCandidates(corpus: string): Exemplar[] {
  const files = readdirSync(resolve(corpus), { withFileTypes: true }).filter(entry => entry.isFile() && entry.name.endsWith('.md'));
  return files.flatMap(file => paragraphs(readFileSync(join(resolve(corpus), file.name), 'utf8')).map((text, i) => ({ id: `${basename(file.name)}-${i + 1}`, source: file.name, text }))).filter(e => e.text.split(/\s+/).length >= thresholds.voice.exemplars.minWords);
}
export async function voiceMoves(runId: string): Promise<string> {
  const dir = store();
  if (voiceFromBook()) throw new AwError('ERROR', 'voice.moves', 'the rules come from the voice book in Trove; give a change of them to the trove:book-writer agent');
  const profile = readFileSync(join(dir, 'profile.json'), 'utf8');
  const exemplars = readJsonl<Exemplar>(join(dir, 'exemplars.jsonl'));
  const result = await callGemini({ step: 'voice.moves', system: `Describe concise reusable author writing moves. Return JSON with a rules string of no more than ${thresholds.voice.bundle.maxRuleLines} lines.`, parts: [profile, JSON.stringify(exemplars)], runId, budget: new Budget(runId, thresholds.budget.voiceMoves), responseSchema: { type: 'OBJECT', properties: { rules: { type: 'STRING' } }, required: ['rules'] } });
  const parsed = result.json as { rules?: unknown };
  if (typeof parsed.rules !== 'string') throw new AwError('ERROR', 'voice.moves', 'missing rules verdict');
  const rules = parsed.rules.split('\n').slice(0, thresholds.voice.bundle.maxRuleLines).join('\n');
  writeFileSync(join(dir, 'rules.md'), rules + '\n');
  refreshVersion(dir);
  return rules;
}
// A long store comes over several calls and in page parts; the loop shared with the library reads all of it.
export function readTroveItem(id: string, run: (args: string[]) => string): string[] {
  const steps = troveRead(id, 'all', ['--no-session']);
  let step = steps.next();
  while (!step.done) step = steps.next(run(step.value));
  return step.value.pages.map((page) => page.text);
}
type Hashes = Record<string, string>;
/** `.sync.json`: the Trove version of the last pull, the form it had, and the hashes of the files it wrote. */
type SyncState = { itemId?: string; version?: number; form?: Form; hashes?: Hashes };
function hashStore(files: Store): Hashes { return Object.fromEntries(STORE_FILES.map(name => [name, sha(files[name] ?? '')])); }
function same(a: Hashes, b: Hashes | undefined): boolean { return b !== undefined && STORE_FILES.every(name => a[name] === b[name]); }
function writeAtomic(path: string, text: string): void { writeFileSync(`${path}.tmp`, text); renameSync(`${path}.tmp`, path); }
function readStore(dir: string): Store { return Object.fromEntries(STORE_FILES.map(name => [name, existsSync(join(dir, name)) ? readFileSync(join(dir, name), 'utf8') : ''])); }
function readState(dir: string): SyncState {
  const path = join(dir, '.sync.json');
  return existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) as SyncState : {};
}
/** True when the voice comes from a Trove voice book, so that a change belongs in the book and not in the local copy. */
export function voiceFromBook(dataRoot?: string): boolean { return readState(join(dataRoot ?? dataOverride ?? configuredDataDir(), 'voice')).form === 'book'; }
type LocalPair = Pair & { book?: boolean };
/** Corrections saved on this computer that the voice book does not hold yet: they stay in use until the book-writer files them. */
function unfiled(dir: string, bookPairs: string): LocalPair[] {
  const key = (pair: Pair): string => JSON.stringify([pair.before, pair.after].map(text => (text ?? '').replace(/\s+/g, ' ').trim()));
  const held = new Set(bookPairs.split('\n').filter(Boolean).map(line => key(JSON.parse(line) as Pair)));
  return readJsonl<LocalPair>(join(dir, 'pairs.jsonl')).filter(pair => !pair.book && !held.has(key(pair)));
}
function trove(args: string[]): string { return execFileSync('trove', args, { encoding: 'utf8', env: allowedEnv(process.env, 'trove') }); }
function findItem(title: string): string | undefined {
  const listing = JSON.parse(trove(['items', 'list', '--json'])) as { items?: Array<{ id?: string; title?: string }> };
  return listing.items?.find(row => row.title === title && typeof row.id === 'string')?.id;
}
/**
 * Brings the voice from Trove to this computer. The Trove book is the author's one voice and only the book-writer agent changes it, so
 * nothing is ever written back. Whatever cannot be read leaves the last good copy in place.
 */
export function voicePull(): string {
  const dir = store(); mkdirSync(dir, { recursive: true });
  try {
    const profileText = readFileSync(join(projectDir(), '.academic-helper', 'profile.md'), 'utf8');
    const authorKey = /^author_key:\s*["']?([^\s"']+)/m.exec(profileText)?.[1];
    if (!authorKey) throw new AwError('ERROR', 'voice.pull', 'author_key missing from project profile');
    const title = `Voice Store — ${authorKey}`;
    const id = findItem(title);
    if (!id) throw new AwError('ERROR', 'voice.pull', 'no Trove voice book found');
    // The version is read before the text: a write in between makes the saved number too old, so the next pull reads again.
    const version = (JSON.parse(trove(['items', 'history', id, '--json', '--no-session'])) as { currentVersion?: unknown }).currentVersion;
    if (typeof version !== 'number') throw new AwError('ERROR', 'voice.pull', 'Trove gave no version number for the voice book; the local copy was kept');
    const state = readState(dir); const local = readStore(dir); const untouched = same(hashStore(local), state.hashes);
    if (untouched && state.itemId === id && state.version === version) return `voice pull: ${title} is already up to date (version ${version})`;
    const { form, files } = readVoiceBook(readTroveItem(id, trove));
    if (STORE_FILES.every(name => !files[name])) throw new AwError('ERROR', 'voice.pull', 'the Trove voice book is empty; the local copy was kept');
    const localEmpty = STORE_FILES.every(name => !local[name]);
    // A store in the old JSON form was written from a computer, so a computer may hold a newer one.
    if (form === 'json' && !localEmpty && !untouched && !same(hashStore(local), hashStore(files))) return `voice pull: the copy on this computer differs from the old store in Trove and was kept — turn it into a voice book: /academic-writer:setup voice`;
    const waiting = form === 'book' ? unfiled(dir, files['pairs.jsonl'] ?? '') : [];
    const next: Store = { ...files, 'pairs.jsonl': `${files['pairs.jsonl'] ?? ''}${waiting.map(pair => `${JSON.stringify(pair)}\n`).join('')}` };
    let kept = '';
    if (!localEmpty && !untouched && !same(hashStore(local), hashStore(next))) {
      const backup = join(dir, 'backups', `local-${sha(JSON.stringify(local)).slice(0, 10)}`);
      mkdirSync(backup, { recursive: true });
      for (const name of STORE_FILES) writeFileSync(join(backup, name), local[name] ?? '');
      kept = `; the copy that was here is in ${backup}`;
    }
    // Every file is written beside its place first, so a failure there leaves the whole local store as it was. A swap that stops half-way
    // is seen by the next pull, because the hashes of the last one no longer fit, and is done again.
    for (const name of STORE_FILES) writeFileSync(join(dir, `.${name}.pull`), next[name] ?? '');
    for (const name of STORE_FILES) renameSync(join(dir, `.${name}.pull`), join(dir, name));
    writeAtomic(join(dir, '.sync.json'), JSON.stringify({ itemId: id, version, form, hashes: hashStore(next) } satisfies SyncState, null, 2));
    return `voice pull: ${title}, version ${version}${kept}${waiting.length ? `; ${waiting.length} correction(s) from this computer are not in the voice book yet — /academic-writer:setup voice files them` : ''}`;
  } catch (error) {
    if (error instanceof AwError) throw error;
    throw new AwError('ERROR', 'voice.pull', error instanceof Error ? error.message : 'Trove could not be read');
  }
}
/** Writes the local store as the pages of a voice book, for the book-writer to file. */
export function voiceBookDraft(): string {
  const dir = store();
  if (!existsSync(join(dir, 'profile.json'))) throw new AwError('ERROR', 'voice.book', 'no local voice store — run /academic-writer:setup voice first');
  const file = join(dir, 'voice-book-draft.md');
  writeFileSync(file, draftVoiceBook(readStore(dir)));
  return file;
}
/** The corrections that wait for the book-writer, in the form of the page "Voice · Corrections". */
export function voiceUnfiled(): string {
  const pairs = readJsonl<LocalPair>(join(store(), 'pairs.jsonl')).filter(pair => !pair.book);
  return pairs.map(pair => `## Academic prose · (say what it shows)\n\n- Before: ${pair.before}\n- After: ${pair.after || TAKEN_OUT}\n`).join('\n');
}
export function voiceProjectDir(): string { return projectDir(); }
