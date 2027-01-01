import { createHash } from 'node:crypto';
import { AwError } from './ledger.ts';

/**
 * The voice book: a Trove book in plain pages that says how one author writes. A person or the `trove:book-writer` agent writes it; this
 * plugin only reads it. One ground for every kind of writing, one page for each kind. The plugin takes the ground, the academic page, the
 * words, the academic passages and the corrections, and passes over every page it does not know.
 */
export type Store = Record<string, string>;
export type Form = 'book' | 'json';
/** What stands after "After:" when the author deleted the text. */
export const TAKEN_OUT = '(taken out)';
export const STORE_FILES = ['profile.json', 'exemplars.jsonl', 'pairs.jsonl', 'style-words.json', 'rules.md'];

const PREFIX = 'Voice · ';
const GROUND = 'Shared ground';
const ACADEMIC = 'Academic prose';
const WORDS = 'Words';
const PASSAGES = 'Passages: academic prose';
const CORRECTIONS = 'Corrections';
const EVERY_KIND = 'In every kind of writing';
const IN_ACADEMIC = 'In academic prose';

const fail = (why: string): AwError => new AwError('ERROR', 'voice.pull', `${why}; the local copy was kept`);
const jsonl = (rows: unknown[]): string => rows.map((row) => `${JSON.stringify(row)}\n`).join('');

/** The parts of a text under headings of one level, by title, in order. */
function parts(text: string, mark: string): Array<{ title: string; body: string }> {
  return text.split(new RegExp(`^${mark} `, 'm')).slice(1).map((chunk) => {
    const end = chunk.indexOf('\n');
    return { title: (end < 0 ? chunk : chunk.slice(0, end)).trim(), body: end < 0 ? '' : chunk.slice(end).trim() };
  });
}
const item = (line: string): string | undefined => /^- (.+)$/.exec(line.trim())?.[1]?.trim();

function readWords(body: string): { banned: unknown[]; capped: unknown[]; filler: string[] } {
  const words = { banned: [] as unknown[], capped: [] as unknown[], filler: [] as string[] };
  const lists = new Map(parts(body, '##').map(({ title, body: list }) => [title, list]));
  for (const title of [EVERY_KIND, IN_ACADEMIC]) {
    const list = lists.get(title);
    if (list === undefined) throw fail(`the page "${PREFIX}${WORDS}" of the voice book has no heading "${title}"`);
    for (const raw of list.split('\n').filter((text) => text.trim())) {
      const line = item(raw) ?? raw;
      const [left = '', better] = line.split(' → ').map((side) => side.trim());
      const replacement = better || null;
      const never = /^Never: (.+)$/.exec(left); const atMost = /^At most (\d+) in a (paragraph|chapter): (.+)$/.exec(left); const out = /^Leave out: (.+)$/.exec(left);
      if (never) words.banned.push({ word: never[1], replacement });
      else if (atMost) words.capped.push({ word: atMost[3], maxPer: atMost[2], max: Number(atMost[1]), replacement });
      else if (out) words.filler.push(out[1] as string);
      else throw fail(`the page "${PREFIX}${WORDS}" of the voice book has a line that cannot be read: "${raw.trim()}"`);
    }
  }
  return words;
}

function readPages(text: string): Store {
  const stray = parts(text, '#').find(({ title }) => !title.startsWith(PREFIX));
  if (stray) throw fail(`the voice book has a page that does not start with "${PREFIX}": "${stray.title}"`);
  const pages = new Map(parts(text, '#').map(({ title, body }) => [title, body.replace(/^> Load this page when:.*\n?/, '').trim()]));
  const page = (title: string): string => pages.get(`${PREFIX}${title}`) ?? '';
  for (const title of [GROUND, ACADEMIC, WORDS, PASSAGES, CORRECTIONS]) if (!page(title)) throw fail(`the voice book has no page "${PREFIX}${title}"`);
  const corrections = parts(page(CORRECTIONS), '##').map(({ title, body }) => {
    const side = (name: string): string => {
      const text = body.split('\n').map(item).find((line) => line?.startsWith(`${name}: `))?.slice(name.length + 2).trim();
      if (!text) throw fail(`the correction "${title}" on the page "${PREFIX}${CORRECTIONS}" of the voice book has no line "- ${name}: "`);
      return text === TAKEN_OUT ? '' : text;
    };
    return { before: side('Before'), after: side('After'), source: title, book: true };
  });
  const pairs = corrections.filter(({ source }) => source.startsWith(`${ACADEMIC} · `) || source.startsWith('Every kind · '));
  return {
    'profile.json': `${JSON.stringify({ schemaVersion: 2, voiceVersion: createHash('sha256').update(text.replace(/\s+/g, ' ').trim()).digest('hex') }, null, 2)}\n`,
    'exemplars.jsonl': jsonl(parts(page(PASSAGES), '##').map(({ title, body }) => ({ id: title, source: title.split(' · ')[0], text: body }))),
    'pairs.jsonl': jsonl(pairs),
    'style-words.json': `${JSON.stringify(readWords(page(WORDS)), null, 2)}\n`,
    'rules.md': `${page(GROUND)}\n\n${page(ACADEMIC)}\n`,
  };
}

/** The form of 0.27.1 to 0.27.x: numbered pages, each one JSON string, a slice of the store. */
const NUMBERED = /# Voice store (\d+)\/(\d+)\s+("[^"\\\n]*(?:\\.[^"\\\n]*)*")/g;
function joinNumbered(text: string): string {
  const found = [...text.matchAll(NUMBERED)];
  if (!found.length || text.replace(NUMBERED, '').trim() || found.some((part, i) => Number(part[1]) !== i + 1 || Number(part[2]) !== found.length)) throw fail('the Trove voice store is missing a page');
  return found.map((part) => JSON.parse(part[3] as string) as string).join('');
}
/** Reads the pages of the voice book, or of the JSON store that `aw voice push` wrote before 0.28. */
export function readVoiceBook(pages: string[]): { form: Form; files: Store } {
  if (pages[0]?.trimStart().startsWith(`# ${PREFIX}`)) return { form: 'book', files: readPages(pages.join('\n')) };
  // The JSON of an old store may be cut anywhere, also inside a word, so nothing is put between its pages.
  const start = pages.join('').trim();
  if (!start) return { form: 'json', files: {} };
  try {
    const value = JSON.parse(start.startsWith('# Voice store ') ? joinNumbered(start) : start) as unknown;
    if (typeof value === 'object' && value !== null && Object.values(value).every((entry) => typeof entry === 'string')) return { form: 'json', files: value as Store };
  } catch (error) { if (error instanceof AwError) throw error; }
  throw fail('the Trove voice book is in a form that this version cannot read');
}

/** The local store as the pages of a new voice book: a draft that the book-writer files and the author then corrects. */
export function draftVoiceBook(files: Store): string {
  const rows = (name: string): Array<Record<string, unknown>> => (files[name] ?? '').split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line) as Record<string, unknown>);
  const words = { banned: [], capped: [], filler: [], ...(files['style-words.json'] ? JSON.parse(files['style-words.json']) as object : {}) } as { banned: Array<{ word: string; replacement?: string | null }>; capped: Array<{ word: string; max: number; maxPer: string; replacement?: string | null }>; filler: string[] };
  const plain = (value: unknown): string => String(value ?? '').replace(/^(#+ )/gm, '\\$1').trim();
  const line = (value: unknown): string => String(value ?? '').replace(/\s+/g, ' ').trim();
  const better = (word: { replacement?: string | null }): string => word.replacement ? ` → ${word.replacement}` : '';
  const page = (title: string, load: string, body: string): string => `# ${PREFIX}${title}\n\n> Load this page when: ${load}.\n\n${body.trim()}\n`;
  return [
    page('Start here', "you write or edit any text in this author's voice", `Read "${PREFIX}${GROUND}", then the page of the kind of writing. Where the two differ, the page of the kind wins. The academic-writer plugin reads this book and never writes it.`),
    page(GROUND, "you write anything in this author's voice", 'Rules that at least two kinds of writing show. Move a rule here from the page of a kind when that is so.'),
    page(ACADEMIC, 'you write or edit an article or a paper', plain(files['rules.md']) || 'No rules yet.'),
    page(WORDS, 'you check a text for words to avoid', `One line for each word: "Never: word → better", "At most N in a paragraph: word → better" or "Leave out: word".\n\n## ${EVERY_KIND}\n\n## ${IN_ACADEMIC}\n\n${[...words.banned.map((word) => `- Never: ${word.word}${better(word)}`), ...words.capped.map((word) => `- At most ${word.max} in a ${word.maxPer}: ${word.word}${better(word)}`), ...words.filler.map((word) => `- Leave out: ${word}`)].join('\n')}`),
    page(PASSAGES, 'you need real paragraphs by the author to match', `Word for word.\n\n${rows('exemplars.jsonl').map((row) => `## ${line(row.source || row.id)} · ${line(row.id)}\n\n${plain(row.text)}`).join('\n\n')}`),
    page(CORRECTIONS, 'you want to see what the author changes in a draft', `The author's own edits.\n\n${rows('pairs.jsonl').map((row, i) => `## ${ACADEMIC} · correction ${i + 1}\n\n- Before: ${line(row.before)}\n- After: ${line(row.after) || TAKEN_OUT}`).join('\n\n')}`),
  ].join('\n');
}
