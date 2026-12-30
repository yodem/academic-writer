import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join, resolve, basename } from 'node:path';
import { execFileSync } from 'node:child_process';
import { dataDir as configuredDataDir, projectDir } from './paths.ts';
import { allowedEnv } from './library/backends.ts';
import { callGemini } from './gemini.ts';
import { AwError, Budget } from './ledger.ts';
import { troveRead } from './library/trove-read.ts';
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
  const names = ['exemplars.jsonl', 'pairs.jsonl', 'style-words.json', 'rules.md'];
  const version = sha(names.map(name => existsSync(join(dir, name)) ? readFileSync(join(dir, name), 'utf8') : '').join('\n'));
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
  for (const file of ['pairs.jsonl', 'CHANGELOG.jsonl']) if (!existsSync(join(dir, file))) writeFileSync(join(dir, file), '');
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
export function readTroveItem(id: string, run: (args: string[]) => string): string {
  const steps = troveRead(id, 'all', ['--no-session']);
  let step = steps.next();
  while (!step.done) step = steps.next(run(step.value));
  return step.value.pages.map((page) => page.text).join('');
}
// Trove refuses a page over 20,000 bytes, so the store travels as numbered pages: each holds one JSON string, a slice of the store.
const PAGE_BYTES = 18_000;
const PAGE_PART = /# Voice store (\d+)\/(\d+)\s+("[^"\\\n]*(?:\\.[^"\\\n]*)*")/g;
export function pageStore(json: string): string {
  const slices: string[] = [];
  let slice = ''; let size = 0;
  for (const char of json) {
    const bytes = Buffer.byteLength(JSON.stringify(char)) - 2;
    if (size + bytes > PAGE_BYTES) { slices.push(slice); slice = ''; size = 0; }
    slice += char; size += bytes;
  }
  slices.push(slice);
  return slices.map((part, i) => `# Voice store ${i + 1}/${slices.length}\n\n${JSON.stringify(part)}\n`).join('\n');
}
/** Reads the paged form, and the older form of one bare JSON page. A missing or repeated page is an error, never a shorter store. */
export function unpageStore(text: string, step = 'voice.sync'): string {
  if (!text.trimStart().startsWith('# Voice store ')) return text;
  const parts = [...text.matchAll(PAGE_PART)];
  if (!parts.length || text.replace(PAGE_PART, '').trim() || parts.some((part, i) => Number(part[1]) !== i + 1 || Number(part[2]) !== parts.length)) throw new AwError('ERROR', step, 'the Trove voice store is missing a page; nothing changed');
  try { return parts.map((part) => JSON.parse(part[3] as string) as string).join(''); }
  catch { throw new AwError('ERROR', step, 'a page of the Trove voice store cannot be read; nothing changed'); }
}
const STORE_FILES = ['profile.json', 'exemplars.jsonl', 'pairs.jsonl', 'style-words.json', 'rules.md', 'CHANGELOG.jsonl'];
// The changelog only records pushes, so it never decides whether a side changed.
const CONTENT_FILES = STORE_FILES.filter(name => name !== 'CHANGELOG.jsonl');
type Store = Record<string, string>;
type Hashes = Record<string, string>;
/** `.sync.json`: the Trove version and content hashes of the last verified sync; `pending` marks a pull that is replacing files. */
type SyncState = { itemId?: string; version?: number; hashes?: Hashes; pending?: Hashes };
export type SyncOptions = { takeTrove?: boolean; overVersion?: number; allowEmpty?: boolean };
/** profile.json carries a derived voiceVersion, which is left out so that only the author's content counts. */
function contentHash(name: string, text: string): string {
  if (name !== 'profile.json' || !text) return sha(text);
  try {
    const { voiceVersion: _derived, ...rest } = JSON.parse(text) as Record<string, unknown>;
    return sha(JSON.stringify(rest));
  } catch { return sha(text); }
}
function hashStore(files: Store): Hashes { return Object.fromEntries(CONTENT_FILES.map(name => [name, contentHash(name, files[name] ?? '')])); }
function differing(a: Hashes, b: Hashes): string[] { return CONTENT_FILES.filter(name => (a[name] ?? sha('')) !== (b[name] ?? sha(''))); }
function hasContent(name: string, text: string): boolean {
  if (!text.trim()) return false;
  if (name !== 'style-words.json') return true;
  try { return Object.values(JSON.parse(text) as Record<string, unknown>).some(value => Array.isArray(value) ? value.length > 0 : Boolean(value)); }
  catch { return true; }
}
function writeAtomic(path: string, text: string): void { writeFileSync(`${path}.tmp`, text); renameSync(`${path}.tmp`, path); }
function readStore(dir: string): Store { return Object.fromEntries(STORE_FILES.map(name => [name, existsSync(join(dir, name)) ? readFileSync(join(dir, name), 'utf8') : ''])); }
function readState(dir: string): SyncState {
  const path = join(dir, '.sync.json');
  return existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) as SyncState : {};
}
function writeState(dir: string, state: SyncState): void { writeAtomic(join(dir, '.sync.json'), JSON.stringify(state, null, 2)); }
/** A complete copy of one store, read back before anything depends on it. */
function exportStore(target: string, files: Store): void {
  mkdirSync(target, { recursive: true });
  for (const name of STORE_FILES) writeFileSync(join(target, name), files[name] ?? '');
  const written = readStore(target);
  if (STORE_FILES.some(name => written[name] !== (files[name] ?? ''))) throw new AwError('ERROR', 'voice.sync', `export to ${target} could not be verified; nothing changed`);
}
function storeId(files: Store): string { return sha(JSON.stringify(STORE_FILES.map(name => files[name] ?? ''))).slice(0, 10); }
/** An `aw voice` command written into a message, complete so that it runs as written: both folders, single-quoted for the shell. */
function awVoice(rest: string): string {
  const quote = (path: string): string => `'${path.replaceAll("'", `'\\''`)}'`;
  return `aw voice ${rest} --data-dir ${quote(dataOverride ?? configuredDataDir())} --project-dir ${quote(projectDir())}`;
}
function trove(args: string[]): string { return execFileSync('trove', args, { encoding: 'utf8', env: allowedEnv(process.env, 'trove') }); }
/** The version is read before the content: a write in between makes the saved number too old, so the next push is refused. */
function readRemote(id: string, step: string): { version: number; files: Store } {
  const version = (JSON.parse(trove(['items', 'history', id, '--json', '--no-session'])) as { currentVersion?: unknown }).currentVersion;
  if (typeof version !== 'number') throw new AwError('ERROR', step, 'Trove gave no version number for the voice store, so a checked write is not possible; nothing changed');
  const text = unpageStore(readTroveItem(id, trove), step);
  return { version, files: text.trim() ? JSON.parse(text) as Store : {} };
}
/** Stages every file first, so a failure there leaves the store untouched; `pending` lets a retry finish a half-done swap. */
function replaceStore(dir: string, files: Store, state: SyncState, next: SyncState): void {
  const local = readStore(dir);
  if (STORE_FILES.some(name => local[name])) exportStore(join(dir, 'backups', `local-${storeId(local)}`), local);
  for (const name of STORE_FILES) writeFileSync(join(dir, `.${name}.pull`), files[name] ?? '');
  writeState(dir, { ...state, pending: hashStore(files) });
  for (const name of STORE_FILES) renameSync(join(dir, `.${name}.pull`), join(dir, name));
  writeState(dir, next);
}
function pullStore(dir: string, title: string, id: string, state: SyncState, options: SyncOptions): string {
  const { version, files: remote } = readRemote(id, 'voice.pull');
  const local = readStore(dir);
  const localHashes = hashStore(local); const remoteHashes = hashStore(remote);
  const synced: SyncState = { itemId: id, version, hashes: remoteHashes };
  const localEmpty = CONTENT_FILES.every(name => !local[name]);
  if (CONTENT_FILES.every(name => !remote[name])) {
    if (localEmpty) throw new AwError('ERROR', 'voice.pull', 'the Trove voice store is empty; nothing to pull');
    // Nothing is left to finish pulling, so the mark of an interrupted pull must not refuse the command named here.
    writeState(dir, { ...state, pending: undefined });
    throw new AwError('ERROR', 'voice.pull', `the Trove voice store is empty; the local store was kept — to publish it run: ${awVoice(`push --over-version ${version}`)}`);
  }
  const same = !differing(localHashes, remoteHashes).length;
  if (same && !state.pending) { writeState(dir, synced); return `voice pull: ${title} is already up to date (version ${version})`; }
  // A file left by an interrupted pull is either the last synced one or the one that was being written.
  const halfPulled = state.pending !== undefined && CONTENT_FILES.every(name => [state.hashes?.[name] ?? sha(''), state.pending?.[name]].includes(localHashes[name]));
  const localUnchanged = state.hashes !== undefined && !differing(localHashes, state.hashes).length;
  if (same || localEmpty || halfPulled || localUnchanged || options.takeTrove) {
    replaceStore(dir, remote, state, synced);
    return `voice pull: synchronized ${title} (version ${version})`;
  }
  if (state.hashes && !differing(remoteHashes, state.hashes).length) {
    writeState(dir, { itemId: id, version, hashes: state.hashes });
    return `voice pull: only the local store changed, so it was kept — publish it with: ${awVoice('push')}`;
  }
  const conflict = join(dir, 'conflicts', `v${version}-${storeId(local)}`);
  exportStore(join(conflict, 'local'), local);
  exportStore(join(conflict, 'trove'), remote);
  const report = join(conflict, 'report.md');
  writeFileSync(report, [
    `# Voice store conflict: ${title}`, '', `Trove version ${version}. Nothing was changed. Files that differ:`, '',
    ...differing(localHashes, remoteHashes).map(name => `- ${name}`), '',
    'Choose one complete store. Complete copies of both are in the local/ and trove/ folders beside this file.',
    `- Keep the Trove copy: ${awVoice('pull --take-trove')}`,
    `- Keep the local copy: ${awVoice(`push --over-version ${version}`)}`, '',
  ].join('\n'));
  // The choice is now the author's, so the mark of an interrupted pull must not refuse the push.
  writeState(dir, { ...state, pending: undefined });
  throw new AwError('ERROR', 'voice.pull', `both the local and the Trove store changed; nothing was changed — see ${report}`);
}
function pushStore(dir: string, title: string, id: string | undefined, state: SyncState, options: SyncOptions): string {
  let local = readStore(dir);
  if (!local['profile.json']) throw new AwError('ERROR', 'voice.push', `no local voice store to push — run: ${awVoice('pull')} (or /academic-writer:setup voice)`);
  if (state.pending) throw new AwError('ERROR', 'voice.push', `the last pull was interrupted — run: ${awVoice('pull')}`);
  let version: number | undefined;
  if (id) {
    const remote = readRemote(id, 'voice.push');
    version = remote.version;
    // Also the retry of a push whose write landed but whose read-back failed.
    if (!differing(hashStore(local), hashStore(remote.files)).length) {
      writeState(dir, { itemId: id, version, hashes: hashStore(local) });
      return `voice push: ${title} is already up to date (version ${version})`;
    }
    const expected = options.overVersion ?? (state.itemId === id ? state.version : undefined);
    if (expected !== version) throw new AwError('ERROR', 'voice.push', `Trove is at version ${version}, ${expected === undefined ? 'and this store was never synchronized with it' : `not version ${expected}`}; nothing was pushed — run: ${awVoice('pull')}`);
    const emptied = CONTENT_FILES.filter(name => hasContent(name, remote.files[name] ?? '') && !hasContent(name, local[name] ?? ''));
    if (emptied.length && !options.allowEmpty) throw new AwError('ERROR', 'voice.push', `this push would empty ${emptied.join(', ')} in Trove; nothing was pushed — add --allow-empty only if that is meant`);
    exportStore(join(dir, 'backups', `trove-v${version}`), remote.files);
  } else if (state.itemId && options.overVersion !== 0) {
    throw new AwError('ERROR', 'voice.push', `the voice store that was synchronized before is no longer in Trove; nothing was pushed — to create it again run: ${awVoice('push --over-version 0')}`);
  }
  const profile = JSON.parse(local['profile.json']) as { voiceVersion?: string };
  if (refreshVersion(dir) !== profile.voiceVersion) {
    const voiceVersion = (JSON.parse(readFileSync(join(dir, 'profile.json'), 'utf8')) as { voiceVersion: string }).voiceVersion;
    writeFileSync(join(dir, 'CHANGELOG.jsonl'), `${local['CHANGELOG.jsonl'] ?? ''}${JSON.stringify({ voiceVersion, at: new Date().toISOString() })}\n`);
  }
  local = readStore(dir);
  const file = join(dir, '.trove-voice.md');
  writeFileSync(file, pageStore(JSON.stringify(local, null, 2)));
  let itemId = id;
  if (itemId) trove(['items', 'put', itemId, '-f', file, '--expect-version', String(version)]);
  else {
    trove(['items', 'import', file, '--title', title]);
    itemId = findItem(title);
    if (!itemId) throw new AwError('ERROR', 'voice.push', 'the new Trove store could not be read back; run the push again');
  }
  const written = readRemote(itemId, 'voice.push');
  if (STORE_FILES.some(name => (written.files[name] ?? '') !== local[name])) throw new AwError('ERROR', 'voice.push', 'Trove does not hold what was pushed, so the sync was not recorded; run the push again');
  writeState(dir, { itemId, version: written.version, hashes: hashStore(local) });
  return `voice push: synchronized ${title} (version ${written.version})`;
}
function findItem(title: string): string | undefined {
  const listing = JSON.parse(trove(['items', 'list', '--json'])) as { items?: Array<{ id?: string; title?: string }> };
  return listing.items?.find(row => row.title === title && typeof row.id === 'string')?.id;
}
/** The Trove copy is the authoritative one. Nothing is joined line by line: a sync takes one complete store or none. */
export function voiceSync(direction: 'push' | 'pull', options: SyncOptions = {}): string {
  const dir = store(); mkdirSync(dir, { recursive: true });
  try {
    const profileText = readFileSync(join(projectDir(), '.academic-helper', 'profile.md'), 'utf8');
    const authorKey = /^author_key:\s*["']?([^\s"']+)/m.exec(profileText)?.[1];
    if (!authorKey) throw new AwError('ERROR', `voice.${direction}`, 'author_key missing from project profile');
    const title = `Voice Store — ${authorKey}`;
    if (direction === 'push' && !existsSync(join(dir, 'profile.json'))) throw new AwError('ERROR', 'voice.push', `no local voice store to push — run: ${awVoice('pull')} (or /academic-writer:setup voice)`);
    const id = findItem(title);
    if (direction === 'push') return pushStore(dir, title, id, readState(dir), options);
    if (!id) throw new AwError('ERROR', 'voice.pull', 'no Trove voice store found');
    return pullStore(dir, title, id, readState(dir), options);
  } catch (error) {
    if (error instanceof AwError) throw error;
    throw new AwError('ERROR', `voice.${direction}`, error instanceof Error ? error.message : 'Trove sync failed');
  }
}
export function voiceProjectDir(): string { return projectDir(); }
