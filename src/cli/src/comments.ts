// The shared store of reviewer comments: `aw comments add|list|respond|mark|import|status`.
// One folder per article, `.academic-helper/reviews/<article>/`, with an append-only events.jsonl that only
// this file writes, under a lock. State is computed from the events and is never saved. Every shape that
// crosses a file boundary is in src/schemas/review-comment.schema.json.
import { closeSync, existsSync, fstatSync, mkdirSync, openSync, readdirSync, readFileSync, readSync, realpathSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { hostname } from 'node:os';
import { basename, dirname, isAbsolute, join, relative, resolve } from 'node:path';
import schemaJson from '../../schemas/review-comment.schema.json' with { type: 'json' };
import thresholds from '../../thresholds.json' with { type: 'json' };
import { checkSchema, type JsonSchema } from './library/jsonschema.ts';
import { marksByRule, quotationsIn } from './quotations.ts';
import { projectDirOr } from './paths.ts';
import { appendWork, inWork, makeWorkFolder } from './work-files.ts';
import { finishWrites } from './writes.ts';

export type Reviewer = 'logic' | 'flow' | 'citations' | 'hebrew' | 'grammar' | 'proofread' | 'editor' | 'author';
export type CommentStatus = 'open' | 'suggested' | 'accepted' | 'rejected' | 'answered' | 'needs-author' | 'declined' | 'resolved' | 'orphaned' | 'doubted';
export type Paragraph = { p: number; part: string; style: string; heading: number | null; text: string; notes?: string[] };
/** Words a comment stood on before they were changed, with what surrounded them. */
export type Words = { quote: string; prefix: string; suffix: string };
export type Place = { part: string; p: number; quote: string; occurrence?: number; file?: string; prefix?: string; suffix?: string; textHash?: string; was?: Words[] };
export type Edit = { part: string; p: number; quote: string; occurrence?: number; replacement: string; prefix?: string; suffix?: string };
export type NewComment = {
  reviewer: Reviewer; kind: 'problem' | 'keep'; category: string; severity: 'high' | 'medium' | 'low';
  part: string; p: number; quote: string; occurrence?: number; body: string; replacement?: string; secondQuote?: Place;
};
export type Outcome = { id: string; outcome: 'suggest' | 'answer' | 'ask-author' | 'decline'; reply: string; edits?: Edit[]; touchesCitation?: boolean };
export type Reply = { wordId?: string; paraId?: string | null; author: string; date?: string | null; body: string; own: boolean; wordBody?: string };
/** An empty `quote` with `was`: the words are gone, and `was` tells which they were, the latest first. */
type Anchor = { part: string; p: number | null; quote: string; prefix: string; suffix: string; occurrence: number; textHash: string; secondQuote?: Place; was?: Words[] };
export type StoredComment = Omit<NewComment, 'p' | 'occurrence'> & Anchor & {
  id: string; author?: string; date?: string | null; wordId?: string; paraId?: string | null; parent: null; wordBody?: string;
  revisionIds?: string[]; revisionAuthor?: string; revisionDate?: string; wordResolved?: boolean;
  status: CommentStatus; outcome?: Outcome; rounds: number; replies: Reply[]; reason?: string;
};
export type FileRef = { path: string; sha256: string; round: number };
type WrittenItem = { id: string; wordId: string | null; paraId: string | null; revisionIds: string[]; replies: { wordId: string; paraId: string | null }[]; resolved: boolean; author: string; date: string; body?: string };
type SkippedItem = { id: string; what: 'suggestion' | 'comment' | 'reply' | 'resolved'; reason: string; detail?: string };
export type ApplyResult = { v: 1; wrote: boolean; out: string | null; sha256: string | null; written: WrittenItem[]; skipped: SkippedItem[]; error?: string };
type Thread = {
  id: string | null; wordId: string; paraId: string | null; parent: null; author: string; date: string | null; body: string;
  part: string; p: number | null; quote: string; occurrence?: number; resolved: boolean; resolvedUnknown?: boolean;
  replies: { wordId: string; paraId: string | null; parent: string; author: string; date: string | null; body: string; own: boolean }[];
};
type Decision = 'pending' | 'accepted' | 'rejected' | 'mixed' | 'changed';
export type ReadResult = { v: 1; sha256: string; threads: Thread[]; suggestions: { id: string; state: Decision; edits?: string[] }[]; missing: string[]; warnings?: string[] };
export type RunState = 'started' | 'finished' | 'failed';
export type ReviewerRun = { reviewer: Reviewer; chapter?: string; state: RunState; ts: string; reason?: string };
type EventBody =
  | { type: 'added'; comment: StoredComment }
  | { type: 'responded'; outcomes: Outcome[] }
  | { type: 'marked'; file: FileRef; written: WrittenItem[]; skipped: SkippedItem[] }
  | { type: 'file'; file: FileRef }
  | { type: 'status'; comment: string; status: CommentStatus; reason?: string }
  | { type: 'reply'; comment: string; reply: Reply }
  | { type: 'anchor'; comment: string; anchor: Anchor | null }
  | { type: 'rejected'; comment: string; edits: Edit[] }
  | { type: 'edited'; comment: string; reply?: number; body: string }
  | { type: 'decided'; comment: string; states: (Settled | null)[] }
  | { type: 'unlinked'; comment: string }
  | { type: 'returned'; to: string; file: FileRef }
  | { type: 'reviewer'; reviewer: Reviewer; state: RunState; reason?: string; chapter?: string };
export type ReviewEvent = { v: 1; id: string; ts: string } & EventBody;
export type RejectedEdit = Edit & { comment: string };
type Settled = 'accepted' | 'rejected' | 'changed';
/** One edit as it went into Word: whose tracked change it is, and what the author decided. `earlier` marks one that was decided before the comment got its latest suggestion. */
export type WrittenEdit = Edit & { author?: string; date?: string; state?: Settled; earlier?: true };
/** `reviewers` is keyed by reviewer and chapter; the value names both. `written` holds every edit that each comment ever had in Word, oldest first,
 * `decided` the comments whose written suggestion the author already decided, `rejected` every edit the author ever rejected. */
export type ReviewState = {
  comments: Map<string, StoredComment>; file: FileRef | null; reviseRounds: number; reviewers: Map<string, ReviewerRun>;
  written: Map<string, WrittenEdit[]>; decided: Set<string>; rejected: RejectedEdit[];
};

const limits = thresholds.review;
const schema = schemaJson as unknown as JsonSchema;
const defs = schemaJson.$defs;
const categories = defs.categories as unknown as Record<Reviewer, { enum: string[] }>;
const fail = (reason: string): Error => new Error(`ERROR comments: ${reason}`);
const sha256 = (data: string | Buffer): string => createHash('sha256').update(data).digest('hex');
/** Problems of a value against one named shape of the schema; empty when it fits. */
export function shapeProblems(name: keyof typeof defs, value: unknown): string[] {
  return checkSchema({ $ref: `#/$defs/${name}` }, value, schema);
}
function parseShape<T>(name: keyof typeof defs, value: unknown, what: string): T {
  const problems = shapeProblems(name, value);
  if (problems.length) throw fail(`${what} does not have the expected shape: ${problems.slice(0, 5).join('; ')}`);
  return value as T;
}

// ---------------------------------------------------------------- text and places

const chars = (text: string): string[] => Array.from(text);
const contextBefore = (text: string, start: number): string => chars(text.slice(0, start)).slice(-limits.contextChars).join('');
const contextAfter = (text: string, end: number): string => chars(text.slice(end)).slice(0, limits.contextChars).join('');
export const hashText = (text: string): string => sha256(text.normalize('NFC'));
const slashes = (path: string): string => path.replace(/\\/g, '/').normalize('NFC');

function hitsOf(text: string, quote: string): number[] {
  const hits: number[] = [];
  for (let at = quote ? text.indexOf(quote) : -1; at >= 0; at = text.indexOf(quote, at + 1)) hits.push(at);
  return hits;
}
const INVISIBLE = /[\u00ad\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/;
const SPACE = /\s/;
/** Text without direction marks and with every space plain, and where each kept character came from. */
function fold(text: string): { text: string; at: number[] } {
  let out = ''; const at: number[] = [];
  for (let i = 0; i < text.length; i += 1) {
    if (INVISIBLE.test(text[i])) continue;
    out += SPACE.test(text[i]) ? ' ' : text[i]; at.push(i);
  }
  return { text: out, at };
}
type Found = { start: number; end: number; quote: string; occurrence: number };
export type Refusal = { code: string; message: string };
export const isRefusal = (value: object): value is Refusal => 'code' in value;

/** The quote in the paragraph. A model drops direction marks and no-break spaces when it copies, so a quote that differs only in those is accepted, and what is kept is the paragraph's own text. */
function findQuote(text: string, quote: string, occurrence: number | undefined): Found | Refusal {
  let spans = hitsOf(text, quote).map((start) => ({ start, end: start + quote.length }));
  if (!spans.length) {
    const folded = fold(text); const wanted = fold(quote).text;
    spans = hitsOf(folded.text, wanted).map((start) => ({ start: folded.at[start], end: folded.at[start + wanted.length - 1] + 1 }));
  }
  if (!spans.length) return { code: 'quote-not-found', message: 'the quote is not in that paragraph' };
  if (occurrence === undefined && spans.length > 1) return { code: 'ambiguous-quote', message: `the quote appears ${spans.length} times in that paragraph: add occurrence` };
  const span = spans[(occurrence ?? 1) - 1];
  if (!span) return { code: 'quote-not-found', message: `the quote appears ${spans.length} time(s) in that paragraph, not ${occurrence}` };
  const own = text.slice(span.start, span.end);
  return { ...span, quote: own, occurrence: hitsOf(text, own).indexOf(span.start) + 1 };
}

/** Inner spans of the quotations in a paragraph, without their marks. A mark that is never closed opens none. */
export const quotationSpans = (text: string): [number, number][] => quotationsIn(text).closed.map(([from, to]) => [from + 1, to - 1]);
/** What no edit may change: the quotations with their marks, and everything from a mark that is never closed. */
function guardedSpans(text: string): [number, number][] {
  const { closed, open } = quotationsIn(text);
  return [...closed, ...(open === undefined ? [] : [[open, text.length] as [number, number]])];
}
/** BlockText is the style pandoc gives a block quotation. */
const isBlockQuotation = (paragraph: Paragraph): boolean => /quot|ציטוט|^BlockText$/i.test(paragraph.style);
/** Brackets with a number, a comma, a page or a citation word in them: (לוי, 1990), (בראשית א, ג), [שם], [@levi]. Wide on purpose: it only decides that something is checked. */
const INLINE_CITATION = /[([][^()[\]]*(?:\d|,|@|\^|עמ['׳]|(?<![א-ת])(?:שם|ראו|ראה|השוו)(?![א-ת])|\b(?:ibid|cf|see|pp?)\b)[^()[\]]*[)\]]/iu;
/** True when a paragraph rests on a source: it has a note, an inline citation or a quotation. */
export function restsOnSource(paragraph: Paragraph): boolean {
  return Boolean(paragraph.notes?.length) || isBlockQuotation(paragraph) || INLINE_CITATION.test(paragraph.text) || guardedSpans(paragraph.text).length > 0;
}
/** True when `text` holds a copy of its own for each of these quotations, in any order. A quotation is given as the forms it may have. */
function holdsEach(text: string, wanted: string[][]): boolean {
  const kinds = [...new Map(wanted.map((forms) => [forms.join('\n'), forms])).entries()];
  const hits = kinds.flatMap(([, forms], kind) => forms.flatMap((form) => hitsOf(text, form).map((start) => ({ kind, start, end: start + form.length })))).sort((a, b) => a.start - b.start);
  const failed = new Set<string>();
  const from = (i: number, free: number, left: number[]): boolean => {
    if (left.every((count) => count === 0)) return true;
    while (i < hits.length && (hits[i]!.start < free || !left[hits[i]!.kind])) i += 1;
    const hit = hits[i]; const key = `${i} ${left}`;
    if (!hit || failed.has(key)) return false;
    if (from(i + 1, hit.end, left.map((count, kind) => kind === hit.kind ? count - 1 : count))) return true;
    // passing over a copy can only help when a copy of another quotation overlaps it
    if (hits.some((other, j) => j > i && other.start < hit.end && other.kind !== hit.kind && left[other.kind]) && from(i + 1, free, left)) return true;
    failed.add(key);
    return false;
  };
  return from(0, 0, kinds.map(([name]) => wanted.filter((forms) => forms.join('\n') === name).length));
}
/** True when an edit would change a quotation or its marks. A longer edit that keeps every quotation as it is is allowed, and so is one that keeps
 * the words and gives them, on both sides, the marks that the author's typography rules ask for. Of two equal quotations each needs its own copy. */
function changesQuotation(paragraph: Paragraph, start: number, end: number, replacement: string): boolean {
  if (isBlockQuotation(paragraph)) return true;
  const { text } = paragraph; const { open } = quotationsIn(text);
  const touched = guardedSpans(text).filter(([from, to]) => start < to && end > from);
  if (touched.some(([from, to]) => start > from || end < to)) return true;
  // what stands after a mark that is never closed is kept with it, the quotations there too
  return !holdsEach(replacement, touched.filter(([from]) => open === undefined || from <= open).map(([from, to]) => {
    const words = text.slice(from + 1, to - 1);
    const marks = from === open ? undefined : marksByRule(words, text[from]!);
    return [...new Set([text.slice(from, to), ...(marks ? [`${marks[0]}${words}${marks[1]}`] : [])])];
  }));
}

type Dump = Map<string, Paragraph>;
/** The text of the article, and of other Word files that a second passage points to. */
export type Texts = { own: Dump; others: Map<string, Dump> };
const placeKey = (part: string, p: number): string => `${part}#${p}`;
const dumpOf = (paragraphs: Paragraph[]): Dump => new Map(paragraphs.map((row) => [placeKey(row.part, row.p), row]));
export function textsOf(paragraphs: Paragraph[], others: Record<string, Paragraph[]> = {}): Texts {
  return { own: dumpOf(paragraphs), others: new Map(Object.entries(others).map(([file, rows]) => [slashes(file), dumpOf(rows)])) };
}
type Located = { paragraph: Paragraph; found: Found };
export function locate(dump: Dump, place: Pick<Place, 'part' | 'p' | 'quote' | 'occurrence'>): Located | Refusal {
  const paragraph = dump.get(placeKey(place.part, place.p));
  if (!paragraph) return { code: 'no-paragraph', message: `there is no paragraph ${place.p} in ${place.part}` };
  const found = findQuote(paragraph.text, place.quote, place.occurrence);
  return isRefusal(found) ? found : { paragraph, found };
}
type PlacedAnchor = Anchor & { p: number };
function anchorAt({ paragraph, found }: Located): PlacedAnchor {
  return {
    part: paragraph.part, p: paragraph.p, quote: found.quote, prefix: contextBefore(paragraph.text, found.start),
    suffix: contextAfter(paragraph.text, found.end), occurrence: found.occurrence, textHash: hashText(paragraph.text),
  };
}
function checkEdit(dump: Dump, edit: Edit): Edit | Refusal {
  const at = locate(dump, edit);
  if (isRefusal(at)) return at;
  if (edit.replacement === at.found.quote) return { code: 'no-change', message: 'the replacement is the same as the quote' };
  if (changesQuotation(at.paragraph, at.found.start, at.found.end, edit.replacement)) return { code: 'inside-quotation', message: 'the replacement changes a quotation or its marks: say it in the comment instead' };
  const { part, p, quote, occurrence, prefix, suffix } = anchorAt(at);
  return { part, p, quote, occurrence, prefix, suffix, replacement: edit.replacement };
}

/** Where a passage sits in changed text, by its exact quote and what surrounds it. Never a guess: null when it is not found, or when two places fit equally.
 * First the same and the neighbouring paragraphs, then the one place in the whole part with the same quote and both surroundings, then a near place where one side changed. */
function reanchor(was: Pick<Anchor, 'part' | 'quote' | 'prefix' | 'suffix'>, dump: Dump, expected: number): PlacedAnchor | null {
  type Candidate = { anchor: PlacedAnchor; distance: number; before: boolean; after: boolean };
  const all: Candidate[] = [];
  for (const paragraph of dump.values()) {
    if (paragraph.part !== was.part) continue;
    const { text } = paragraph;
    hitsOf(text, was.quote).forEach((start, index) => {
      const end = start + was.quote.length;
      // a side shorter than contextChars ends at the paragraph's edge, so it must end there now too
      const before = text.slice(0, start).endsWith(was.prefix) && (start === was.prefix.length || chars(was.prefix).length === limits.contextChars);
      const after = text.startsWith(was.suffix, end) && (end + was.suffix.length === text.length || chars(was.suffix).length === limits.contextChars);
      if (before || after) all.push({ anchor: anchorAt({ paragraph, found: { start, end, quote: was.quote, occurrence: index + 1 } }), distance: Math.abs(paragraph.p - expected), before, after });
    });
  }
  const whole = all.filter((c) => c.before && c.after);
  const oneSide = all.filter((c) => (c.before && was.prefix !== '') || (c.after && was.suffix !== ''));
  const near = (list: Candidate[], distance: number): Candidate[] => list.filter((c) => c.distance <= distance);
  const tiers = [near(whole, 0), near(whole, limits.neighbourParagraphs), whole, near(oneSide, 0), near(oneSide, limits.neighbourParagraphs)];
  const tier = tiers.find((list) => list.length > 0);
  return tier?.length === 1 ? tier[0].anchor : null;
}
type Spot = Words & { was?: Words[] };
/** The older words to remember when a place gets another quote. With `around`, also when only what surrounds the words changed, so that they are known again when that is undone. */
const wordsBefore = (old: Spot, quote: string, around?: Words): { was?: Words[] } => {
  const other = old.quote !== quote || (around !== undefined && (old.prefix !== around.prefix || old.suffix !== around.suffix));
  const was = [...(old.quote && other ? [{ quote: old.quote, prefix: old.prefix, suffix: old.suffix }] : []), ...(old.was ?? [])];
  return was.length ? { was } : {};
};
/** A place by its words as they are now or, when a suggestion that had changed them was rejected, by its earlier ones. */
function findWords(old: Spot, part: string, dump: Dump, expected: number): PlacedAnchor | null {
  const was = old.was ?? [];
  for (const [i, words] of [old, ...was].entries()) {
    const found = words.quote ? reanchor({ part, ...words }, dump, expected) : null;
    if (found) return { ...found, ...(was.length > i ? { was: was.slice(i) } : {}) };
  }
  return null;
}
const secondWords = (second: Place): Spot => ({ quote: second.quote, prefix: second.prefix ?? '', suffix: second.suffix ?? '', ...(second.was ? { was: second.was } : {}) });
/** The second passage in changed text; null when it is lost. One in a file whose text was not given stays as it is. */
function secondNow(second: Place, texts: Texts): Place | null {
  const dump = second.file === undefined ? texts.own : texts.others.get(second.file);
  if (!dump) return second;
  const moved = findWords(secondWords(second), second.part, dump, second.p);
  return moved && { ...moved, ...(second.file === undefined ? {} : { file: second.file }) };
}
type Range = { start: number; end: number };
const spanIn = (dump: Dump, at: Anchor): Range | undefined => {
  const located = at.p === null || !at.quote ? undefined : locate(dump, { ...at, p: at.p });
  return located && !isRefusal(located) ? located.found : undefined;
};
/** Where a comment that has a thread in Word stands. Word holds the thread, so its paragraph is the place. The words the store knows are kept when they
 * are there: Word can hold less of them than a suggestion made of them. */
function placeInWord(comment: StoredComment, texts: Texts, word: Anchor | undefined): Anchor {
  const found = findWords(comment, comment.part, texts.own, word?.p ?? comment.p ?? Infinity);
  if (!word) return found ?? withoutWords(comment, texts.own, null);
  const mine = found?.p === word.p && found.part === word.part ? found : null;
  if (!word.quote) return mine ?? withoutWords(comment, texts.own, word.p);
  const [a, b] = [mine && spanIn(texts.own, mine), spanIn(texts.own, word)];
  if (mine && a && b && a.start < b.end && b.start < a.end && a.end - a.start >= b.end - b.start) return mine;
  return { ...word, ...wordsBefore(comment, word.quote) };
}
/** The place of a comment whose words are gone: the paragraph, as far as it can still be told, and the words it stood on. */
function withoutWords(comment: StoredComment, dump: Dump, p: number | null): Anchor {
  const { part, prefix, suffix } = comment;
  const rows = [...dump.values()].filter((row) => row.part === part);
  const only = (holds: (text: string) => boolean): Paragraph | undefined => { const fit = rows.filter((row) => holds(row.text)); return fit.length === 1 ? fit[0] : undefined; };
  const around = (text: string): boolean => [prefix, suffix].some((side) => side.trim() !== '' && text.includes(side));
  const old = comment.p === null ? undefined : dump.get(placeKey(part, comment.p));
  const row = p !== null ? dump.get(placeKey(part, p)) : (prefix + suffix).trim() === '' ? undefined
    : only((text) => text.includes(prefix + suffix)) ?? (old && around(old.text) ? old : only(around));
  return { part, p: p ?? row?.p ?? null, quote: '', prefix, suffix, occurrence: 1, textHash: row ? hashText(row.text) : '', ...wordsBefore(comment, '') };
}

type Change = Range & { replacement: string };
/** The part of a change that is new: whole words that open or close both sides are left out. */
function core(span: Span): Change {
  const [was, now] = [span.quote, span.replacement].map((text) => text.split(/(\s+)/u));
  let head = 0; let tail = 0;
  while (head < Math.min(was.length, now.length) && was[head] === now[head]) head += 1;
  while (tail < Math.min(was.length, now.length) - head && was[was.length - 1 - tail] === now[now.length - 1 - tail]) tail += 1;
  const size = (words: string[]): number => words.join('').length;
  return { start: span.start + size(was.slice(0, head)), end: span.end - size(was.slice(was.length - tail)), replacement: now.slice(head, now.length - tail).join('') };
}
/** Text that our own edits changed: `edits` stand in `before`, and each of them was written. */
export type Rewritten = { before: Texts; edits: Edit[] };
/** Where a place goes when our own suggestions change its paragraph: to the new words, or to none when they are taken out. Undefined when no edit is in that paragraph or the text is not what the edits give. */
function carried(at: { part: string; p: number; quote: string; occurrence?: number }, { before, edits }: Rewritten, now: Texts): PlacedAnchor | undefined {
  const key = placeKey(at.part, at.p);
  const after = now.own.get(key); const here = edits.filter((edit) => placeKey(edit.part, edit.p) === key);
  const old = locate(before.own, at);
  if (!after || !here.length || isRefusal(old) || proposedParagraphs(here, before)[0]?.text !== after.text) return undefined;
  const changes = [...new Map(spansOf('', here, before).map(core).map((change) => [JSON.stringify(change), change])).values()];
  let { start, end } = old.found;
  for (const change of changes) if (change.start < old.found.end && old.found.start < change.end) { start = Math.min(start, change.start); end = Math.max(end, change.end); }
  const moved = (place: number): number => changes.reduce((sum, change) => change.end <= place ? sum + change.replacement.length - (change.end - change.start) : sum, place);
  const [from, to] = [moved(start), moved(end)];
  const quote = after.text.slice(from, to);
  return anchorAt({ paragraph: after, found: { start: from, end: to, quote, occurrence: hitsOf(after.text, quote).indexOf(from) + 1 || 1 } });
}
/** Both passages of a comment after our own edits; undefined when none of them stands in a paragraph we changed. */
function carriedComment(comment: StoredComment, rewritten: Rewritten, texts: Texts): Anchor | undefined {
  const { secondQuote: second } = comment;
  const first = comment.p === null || !comment.quote ? undefined : carried({ ...comment, p: comment.p }, rewritten, texts);
  const other = second && second.file === undefined ? carried(second, rewritten, texts) : undefined;
  if (!first && !other) return undefined;
  const place = first ? first.quote ? { ...first, ...wordsBefore(comment, first.quote, first) } : withoutWords(comment, texts.own, first.p) : findWords(comment, comment.part, texts.own, comment.p ?? Infinity);
  if (!place) return undefined;
  if (!second) return place;
  // when its words are taken out, the second passage is the rest of its paragraph
  const rest = other && (other.quote ? other : { ...other, prefix: '', suffix: '', quote: texts.own.get(placeKey(other.part, other.p))!.text });
  return { ...place, secondQuote: rest?.quote ? { ...rest, ...wordsBefore(secondWords(second), rest.quote, secondWords(rest)) } : secondNow(second, texts) ?? second };
}

// ---------------------------------------------------------------- new comments

const INVISIBLE_ALL = new RegExp(INVISIBLE.source, 'g');
/** Without the characters that cannot be in a Word file, which are left out when a comment is written. */
// eslint-disable-next-line no-control-regex
const bare = (text: string): string => text.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]/g, '');
const sameText = (a: string, b: string): boolean => plain(bare(a)) === plain(bare(b));
const plain = (text: string): string => fold(text).text.normalize('NFC').replace(/ +/g, ' ').trim();
const commentId = (...parts: (string | number | null)[]): string => `c-${sha256(JSON.stringify(parts)).slice(0, 12)}`;

/** One reviewer's comment checked against the text: the stored form, or why it is refused. */
export function checkComment(value: unknown, texts: Texts): StoredComment | Refusal {
  const problems = shapeProblems('newComment', value);
  if (problems.length) return { code: 'bad-shape', message: problems.slice(0, 5).join('; ') };
  const comment = value as NewComment;
  if (comment.reviewer === 'author') return { code: 'wrong-reviewer', message: "the author's comments come only from Word (aw comments import)" };
  if (!categories[comment.reviewer].enum.includes(comment.category)) return { code: 'wrong-category', message: `${comment.category} is not one of ${comment.reviewer}: ${categories[comment.reviewer].enum.join(', ')}` };
  if (comment.replacement !== undefined && (comment.kind === 'keep' || defs.noReplacement.enum.includes(comment.reviewer))) return { code: 'replacement-not-allowed', message: comment.kind === 'keep' ? 'a keep comment has no replacement' : `${comment.reviewer} comments and never edits` };
  const at = locate(texts.own, comment);
  if (isRefusal(at)) return at;
  const anchor = anchorAt(at);
  if (comment.replacement !== undefined) {
    const { part, p, quote, occurrence, replacement } = comment;
    const edit = checkEdit(texts.own, { part, p, quote, occurrence, replacement });
    if (isRefusal(edit)) return edit;
  }
  let secondQuote: Place | undefined;
  if (comment.secondQuote) {
    const file = comment.secondQuote.file === undefined ? undefined : slashes(comment.secondQuote.file);
    const dump = file === undefined ? texts.own : texts.others.get(file);
    if (!dump) return { code: 'no-second-text', message: `the second quote is in ${file}: pass its text with --paragraphs-for ${file}=<dump>` };
    const second = locate(dump, comment.secondQuote);
    if (isRefusal(second)) return { code: second.code, message: `second quote: ${second.message}` };
    if (file === undefined && second.paragraph === at.paragraph && second.found.start < at.found.end && second.found.end > at.found.start) return { code: 'second-quote-missing', message: 'the second quote must be another place' };
    secondQuote = { ...anchorAt(second), ...(file === undefined ? {} : { file }) };
  } else if (defs.twoQuotes.enum.includes(comment.category)) return { code: 'second-quote-missing', message: `${comment.category} needs both passages: add secondQuote` };
  return {
    // occurrence and replacement are part of the id, so the same remark on two places, or two different fixes, both stay
    id: commentId(comment.reviewer, comment.category, plain(anchor.quote), anchor.occurrence, anchor.textHash, plain(comment.body), comment.replacement ?? null),
    reviewer: comment.reviewer, kind: comment.kind, category: comment.category, severity: comment.severity, ...anchor, body: comment.body,
    ...(comment.replacement !== undefined ? { replacement: comment.replacement } : {}), ...(secondQuote ? { secondQuote } : {}),
    parent: null, status: 'open', rounds: 0, replies: [],
  };
}

// ---------------------------------------------------------------- state from events

const AFTER_OUTCOME: Record<Outcome['outcome'], CommentStatus> = { suggest: 'suggested', answer: 'answered', 'ask-author': 'needs-author', decline: 'declined' };
const replyKey = (reply: Reply): string => JSON.stringify([reply.author, reply.date ?? null, plain(reply.body)]);
function hasReply(comment: StoredComment, reply: Reply): boolean {
  return comment.replies.some((known) => (reply.paraId && known.paraId === reply.paraId) || replyKey(known) === replyKey(reply)
    || (known.own && plain(known.body) === plain(reply.body)));
}

const MIXED = 'some of its edits were accepted and some rejected';
const BY_HAND = 'the author changed the passage by hand';
/** The edit a reviewer offered with the comment itself. */
const ownEdit = (c: StoredComment): Edit[] => c.replacement !== undefined && c.p !== null ? [{ part: c.part, p: c.p, quote: c.quote, occurrence: c.occurrence, prefix: c.prefix, suffix: c.suffix, replacement: c.replacement }] : [];

/** The state after these events. A pure function: the same events, repeated lines included, always give the same state. */
export function computeState(events: readonly ReviewEvent[]): ReviewState {
  const state: ReviewState = { comments: new Map(), file: null, reviseRounds: 0, reviewers: new Map(), written: new Map(), decided: new Set(), rejected: [] };
  const beforeOrphan = new Map<string, CommentStatus>();
  const seen = new Set<string>();
  for (const event of structuredClone(events) as ReviewEvent[]) {
    if (seen.has(event.id)) continue;
    seen.add(event.id);
    if (event.type === 'added') {
      if (!state.comments.has(event.comment.id)) state.comments.set(event.comment.id, event.comment);
    } else if (event.type === 'responded') {
      state.reviseRounds += 1;
      for (const outcome of event.outcomes) {
        const comment = state.comments.get(outcome.id);
        if (!comment) continue;
        comment.outcome = outcome; comment.rounds += 1; comment.status = AFTER_OUTCOME[outcome.outcome];
        delete comment.reason;
      }
    } else if (event.type === 'marked') {
      state.file = event.file;
      for (const item of event.written) {
        const comment = state.comments.get(item.id);
        if (!comment) continue;
        if (item.wordId !== null) {
          if (comment.wordId === undefined) { comment.author = item.author; comment.date = item.date; }
          comment.wordId = item.wordId; comment.paraId = item.paraId; comment.wordResolved = item.resolved;
          if (item.body !== undefined) comment.wordBody = item.body;
        }
        for (const reply of item.replies) comment.replies.push({ ...reply, author: item.author, date: item.date, body: comment.outcome?.reply ?? '', own: true });
        if (item.revisionIds.length) {
          comment.revisionIds = item.revisionIds; comment.revisionAuthor = item.author; comment.revisionDate = item.date;
          // an earlier suggestion that still waits in Word keeps its own author, date and state
          const past = (state.written.get(comment.id) ?? []).map((edit): WrittenEdit => edit.state ? { ...edit, earlier: true } : edit);
          const now = comment.outcome?.outcome === 'suggest' ? comment.outcome.edits ?? [] : ownEdit(comment);
          state.written.set(comment.id, [...past, ...now.map((edit) => ({ ...edit, author: item.author, date: item.date }))]);
          state.decided.delete(comment.id);
          if (comment.status === 'open') comment.status = 'suggested';
        }
      }
      for (const item of event.skipped) {
        const comment = state.comments.get(item.id);
        if (!comment || item.what !== 'suggestion' || event.written.some((done) => done.id === item.id && done.revisionIds.length)) continue;
        if (comment.status !== 'open' && comment.status !== 'suggested') continue;
        comment.status = item.reason === 'note-edit' ? 'needs-author' : 'open';
        comment.reason = `suggestion not written: ${item.reason}`;
      }
    } else if (event.type === 'file') state.file = event.file;
    else if (event.type === 'returned') {
      const until = events.findIndex((past) => past.id === event.to);
      if (until < 0) continue;
      const { rejected } = state;
      Object.assign(state, computeState(events.slice(0, until + 1)), { file: event.file, rejected });
    } else if (event.type === 'rejected') state.rejected.push(...event.edits.map((edit) => ({ ...edit, comment: event.comment })));
    else if (event.type === 'decided') state.written.set(event.comment, (state.written.get(event.comment) ?? []).map((edit, i) => { const now = event.states[i]; return edit.state || !now ? edit : { ...edit, state: now }; }));
    else if (event.type === 'reviewer') {
      const { reviewer, chapter, state: runState, ts, reason } = event;
      state.reviewers.set(JSON.stringify([reviewer, chapter ?? null]), { reviewer, ...(chapter === undefined ? {} : { chapter }), state: runState, ts, ...(reason ? { reason } : {}) });
    } else {
      const comment = state.comments.get(event.comment);
      if (!comment) continue;
      if (event.type === 'status') {
        comment.status = event.status;
        if (event.status === 'accepted' || event.status === 'rejected' || event.reason === MIXED || event.reason === BY_HAND) {
          state.decided.add(comment.id);
          const all: Settled = event.status === 'accepted' || event.status === 'rejected' ? event.status : 'changed';
          state.written.set(comment.id, (state.written.get(comment.id) ?? []).map((edit) => ({ ...edit, state: edit.state ?? all })));
        }
        if (event.reason) comment.reason = event.reason; else delete comment.reason;
        // these two follow what the author did to the thread in Word
        if (event.status === 'resolved') comment.wordResolved = true;
        if (event.status === 'open') comment.wordResolved = false;
      } else if (event.type === 'reply') {
        if (!hasReply(comment, event.reply)) comment.replies.push(event.reply);
      } else if (event.type === 'unlinked') comment.wordResolved = false;
      else if (event.type === 'edited') {
        const reply = event.reply === undefined ? undefined : comment.replies[event.reply];
        if (event.reply !== undefined) { if (reply) { if (reply.own) reply.wordBody = event.body; else reply.body = event.body; } }
        else if (comment.reviewer === 'author') comment.body = event.body;
        else comment.wordBody = event.body;
      } else if (event.anchor === null) {
        // only an open comment that is not in Word can lose its place: one in Word stands where its thread is, and a doubted one is in the report whatever happens
        if (comment.status === 'open' && comment.wordId === undefined) { beforeOrphan.set(comment.id, comment.status); comment.status = 'orphaned'; }
      } else {
        delete comment.was;
        Object.assign(comment, event.anchor);
        if (comment.status === 'orphaned') comment.status = beforeOrphan.get(comment.id) ?? 'open';
      }
    }
  }
  return state;
}
/** Comments that revise must give an outcome: open problems, and a keep note once a person wrote back on it. */
export function pending(state: ReviewState): StoredComment[] {
  return [...state.comments.values()].filter((c) => c.status === 'open' && (c.kind === 'problem' || c.replies.some((reply) => !reply.own)));
}

/** True while the last word in an open thread is a person's. */
const unansweredReply = (c: StoredComment): boolean => c.status === 'open' && c.replies.length > 0 && !c.replies[c.replies.length - 1]!.own;
/** Why a comment is open although its thread is not in the Word file: the text it stood on was deleted before the author got an answer. */
const THREAD_GONE = 'the text under this comment was deleted before it was answered';
const REWRITTEN = 'its words were changed after it was marked resolved';
export const threadGone = (c: StoredComment | undefined): boolean => c?.reason === THREAD_GONE;
/** The words a comment is about: those it stands on, or the last ones it stood on. */
export const wordsOf = (c: Pick<StoredComment, 'quote' | 'was'>): string => c.quote || (c.was?.[0]?.quote ?? '');
/** A comment stands on words of the text, and its suggestion was made for the words that are there now. */
export const wordsStand = (c: StoredComment): boolean => c.p !== null && c.quote !== '' && !(c.replacement !== undefined && c.was?.some((words) => words.quote !== c.quote));
/** A new comment that can go into Word. */
export const writable = (c: StoredComment): boolean => c.wordId === undefined && c.status === 'open' && wordsStand(c);

// ---------------------------------------------------------------- the folder, the events file and the lock

/** `x.md`, `x.docx` and `x.review-2.docx` are one article: its name, and the round a review copy carries. */
export const splitName = (file: string): { stem: string; round: number } => {
  const bare = basename(file).normalize('NFC').replace(/\.(docx|md|markdown)$/i, '');
  const review = /^(.+)\.review-(\d+)$/.exec(bare);
  return review ? { stem: review[1], round: Number(review[2]) } : { stem: bare, round: 0 };
};
function realFolder(folder: string): string { try { return realpathSync(folder); } catch { return resolve(folder); } }
function relativeTo(project: string, file: string): string {
  const full = resolve(project, file);
  const real = join(realFolder(dirname(full)), basename(full));
  const inside = relative(realFolder(project), real);
  return slashes(inside.startsWith('..') || isAbsolute(inside) ? real : inside);
}
/** The review folder of an article. The draft, the Word file and every review copy of it (same folder, same name) share one; the hash keeps two articles with one name apart. */
export function reviewFolder(project: string, article: string): string {
  const { stem } = splitName(article);
  if (!stem) throw fail('--article needs a file name');
  const place = relativeTo(project, join(dirname(article), stem));
  const name = chars(stem.replace(/[^\p{L}\p{M}\p{N}_-]+/gu, '-').replace(/^-+|-+$/g, '')).slice(0, limits.articleNameChars).join('');
  return join(project, '.academic-helper', 'reviews', `${name || 'article'}-${sha256(place).slice(0, 8)}`);
}
/** `<name>.review-N.docx` beside the article, with the first N above every such file and every recorded round. */
export function nextReviewFile(project: string, article: string, file: FileRef | null): string {
  const { stem } = splitName(article);
  const folder = dirname(resolve(project, article));
  const names = existsSync(folder) ? readdirSync(folder) : [];
  const rounds = names.filter((name) => /\.docx$/i.test(name)).map(splitName).filter((name) => name.stem === stem).map((name) => name.round);
  return join(folder, `${stem}.review-${Math.max(0, file?.round ?? 0, ...rounds) + 1}.docx`);
}

/** Every event that can be read, and how many lines could not: a command stopped in the middle leaves a cut last line. */
export function readEvents(folder: string): { events: ReviewEvent[]; unreadable: number } {
  const file = join(folder, 'events.jsonl');
  if (!existsSync(file)) return { events: [], unreadable: 0 };
  inWork(file);
  const events: ReviewEvent[] = []; let unreadable = 0;
  for (const line of readFileSync(file, 'utf8').split('\n')) {
    if (!line.trim()) continue;
    try {
      const value: unknown = JSON.parse(line);
      if (shapeProblems('event', value).length) unreadable += 1; else events.push(value as ReviewEvent);
    } catch { unreadable += 1; }
  }
  return { events, unreadable };
}
function endsCut(file: string): boolean {
  if (!existsSync(file)) return false;
  const handle = openSync(file, 'r');
  try {
    const { size } = fstatSync(handle);
    if (!size) return false;
    const last = Buffer.alloc(1);
    readSync(handle, last, 0, 1, size - 1);
    return last[0] !== 0x0a;
  } finally { closeSync(handle); }
}
function asEvents(bodies: EventBody[]): ReviewEvent[] {
  const ts = new Date().toISOString();
  return bodies.map((body) => parseShape<ReviewEvent>('event', { v: 1, id: randomUUID(), ts, ...body }, 'an event'));
}

type Owner = { pid: number; host: string; token: string };
function lockOwner(lock: string): Owner | undefined {
  try {
    const owner = JSON.parse(readFileSync(join(lock, 'owner'), 'utf8')) as Partial<Owner> | null;
    if (owner && Number.isInteger(owner.pid) && Number(owner.pid) > 0 && typeof owner.host === 'string' && /^[\w-]+$/.test(String(owner.token))) return owner as Owner;
  } catch { /* no owner to read */ }
  return undefined;
}
export function alive(pid: number): boolean {
  try { process.kill(pid, 0); return true; } catch (error) { return (error as NodeJS.ErrnoException).code !== 'ESRCH'; }
}
/** Move a lock whose holder is gone out of the way. The new name belongs to that holder and the folder is never empty, so a second taker cannot move a newer lock onto it. */
function takeOverLock(lock: string): void {
  try {
    const owner = lockOwner(lock);
    const made = statSync(lock).mtimeMs; const age = Date.now() - made;
    // the lock is never held across an await, so one with this process id was left by an earlier process
    const gone = age > (owner ? limits.lockStaleMs : limits.lockUnownedStaleMs) || (owner?.host === hostname() && (owner.pid === process.pid || !alive(owner.pid)));
    if (!gone) return;
    const aside = `${lock}.stale-${owner?.token ?? Math.trunc(made)}`;
    if (!owner) writeFileSync(join(lock, 'taken'), '');
    renameSync(lock, aside);
  } catch { /* released or taken meanwhile */ }
}
/** One writer at a time per article, across processes. A folder is the lock because creating one either works or fails on every system, Windows too. */
export function withStoreLock<T>(folder: string, work: () => T): T {
  const lock = inWork(join(makeWorkFolder(folder), 'events.lock'));
  const token = randomUUID();
  const deadline = Date.now() + limits.lockWaitMs;
  // Windows answers EPERM or EACCES for a moment while another process removes the folder
  const busy = process.platform === 'win32' ? ['EEXIST', 'EPERM', 'EACCES'] : ['EEXIST'];
  for (;;) {
    try { mkdirSync(lock); break; } catch (error) {
      if (!busy.includes(String((error as NodeJS.ErrnoException).code))) throw error;
      takeOverLock(lock);
      if (Date.now() > deadline) throw fail(`another command is writing to this review; if none is running, remove ${lock}`);
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 20);
    }
  }
  try {
    // wx: if this process slept so long that its lock was taken over, it must not claim the new one
    writeFileSync(join(lock, 'owner'), JSON.stringify({ pid: process.pid, host: hostname(), token }), { flag: 'wx' });
    return work();
  } finally {
    // only our own lock; a failure here must not hide what the work returned or threw
    try { if (lockOwner(lock)?.token === token) rmSync(lock, { recursive: true, force: true, maxRetries: 3 }); } catch { /* left for the next taker */ }
  }
}

// ---------------------------------------------------------------- what the commands do

/** `chapter` and `scope` are set for one chapter of a book in one Word file: its reviewers are recorded by chapter, and its round has a folder of its own. */
export type Store = { project: string; article: string; folder: string; chapter?: string; scope?: string };
/** The review of an article. What an earlier command left half done when it was stopped is finished first. */
export function openStore(project: string, article: string): Store {
  const store = { project, article, folder: reviewFolder(project, article) };
  finishWrites(store);
  return store;
}
export const loadState = (store: Store): ReviewState => computeState(readEvents(store.folder).events);
type Now = { state: ReviewState; events: ReviewEvent[]; /** the state once these happened too */ after: (bodies: EventBody[]) => ReviewState };
/** Read, decide and append as one step, so two commands never decide on the same old state. One write, on a line of its own even after a cut line. */
function update<T>(store: Store, decide: (now: Now) => { events: EventBody[]; result: T }): T {
  return withStoreLock(store.folder, () => {
    const { events } = readEvents(store.folder);
    const { events: bodies, result } = decide({ state: computeState(events), events, after: (more) => computeState([...events, ...asEvents(more)]) });
    if (bodies.length) {
      const file = join(store.folder, 'events.jsonl');
      const lines = asEvents(bodies).map((event) => `${JSON.stringify(event)}\n`).join('');
      appendWork(file, `${endsCut(file) ? '\n' : ''}${lines}`);
    }
    return result;
  });
}

export type AddResult = { added: string[]; unchanged: string[]; refused: ({ index: number } & Refusal)[]; rejectedBefore?: StoredComment[] };
/** With `skipRejected`, a new comment that offers a change the author already rejected is not added: it comes back in `rejectedBefore`.
 * With `asked`, the author asks for these changes now: one that was already settled is offered again, as a comment of its own. */
export function addComments(store: Store, values: unknown[], texts: Texts, reviewer?: string, options: { skipRejected?: boolean; asked?: boolean } = {}): AddResult {
  return update(store, ({ state }) => {
    const result: AddResult = { added: [], unchanged: [], refused: [] }; const events: EventBody[] = [];
    values.forEach((value, index) => {
      let checked = checkComment(value, texts);
      if (!isRefusal(checked) && reviewer && checked.reviewer !== reviewer) checked = { code: 'wrong-reviewer', message: `this comment is from ${checked.reviewer}, not ${reviewer}` };
      if (options.asked && !isRefusal(checked) && checked.replacement !== undefined) {
        const settled = (id: string): boolean => { const old = state.comments.get(id); return old !== undefined && (old.wordId !== undefined || old.status !== 'open'); };
        const { id } = checked;
        for (let n = 2; settled(checked.id); n += 1) checked = { ...checked, id: commentId(id, n) };
      }
      if (isRefusal(checked)) result.refused.push({ index, code: checked.code, message: checked.message });
      else if (state.comments.has(checked.id) || result.added.includes(checked.id)) result.unchanged.push(checked.id);
      else if (options.skipRejected && ownEdit(checked).some((edit) => wasRejected(state, (checked as StoredComment).id, edit))) (result.rejectedBefore ??= []).push(checked);
      else { result.added.push(checked.id); events.push({ type: 'added', comment: checked }); }
    });
    return { events, result };
  });
}

const replacements = (outcome: Outcome): string => JSON.stringify((outcome.edits ?? []).map((edit) => edit.replacement));
const sameOutcome = (a: Outcome | undefined, b: Outcome): boolean => a !== undefined && a.outcome === b.outcome && a.reply === b.reply
  && Boolean(a.touchesCitation) === Boolean(b.touchesCitation) && replacements(a) === replacements(b);

/** The outcomes to record: exactly one for every comment in `open`. Throws, naming every problem, when the plan does not fit. */
function planned(state: ReviewState, outcomes: Outcome[], open: Set<string>, texts: Texts): { recorded: Outcome[]; unchanged: string[] } {
  const problems: string[] = []; const recorded: Outcome[] = []; const unchanged: string[] = [];
  const answered = new Set<string>();
  for (const outcome of outcomes) {
    const comment = state.comments.get(outcome.id);
    if (answered.has(outcome.id)) { problems.push(`${outcome.id}: answered twice`); continue; }
    answered.add(outcome.id);
    if (!comment) { problems.push(`${outcome.id}: no such comment`); continue; }
    if (!open.has(outcome.id)) {
      if (sameOutcome(comment.outcome, outcome)) unchanged.push(outcome.id);
      else problems.push(`${outcome.id}: not open (${comment.status === 'open' ? 'a keep note' : comment.status})`);
      continue;
    }
    const checked = checkOutcome(outcome, texts);
    if (isRefusal(checked)) problems.push(`${outcome.id}: ${checked.message}`); else recorded.push(checked);
  }
  for (const id of open) if (!answered.has(id)) problems.push(`${id}: open and not answered`);
  if (problems.length) throw fail(`the plan was not recorded:\n${problems.join('\n')}`);
  return { recorded, unchanged };
}
/** An outcome with its edits found in the text, or everything that is wrong with it. */
function checkOutcome(outcome: Outcome, texts: Texts): Outcome | Refusal {
  if ((outcome.outcome === 'suggest') !== Boolean(outcome.edits?.length)) return { code: 'bad-shape', message: outcome.outcome === 'suggest' ? 'a suggestion needs edits' : 'only a suggestion carries edits' };
  const edits: Edit[] = []; const refused: Refusal[] = [];
  for (const edit of outcome.edits ?? []) {
    const checked = edit.part === 'body' ? checkEdit(texts.own, edit) : { code: 'note-edit', message: 'text inside a note cannot be a suggestion' };
    if (isRefusal(checked)) refused.push(checked); else edits.push(checked);
  }
  if (refused.length) return { code: refused[0].code, message: refused.map((r) => `${r.code}, ${r.message}`).join('; ') };
  return { ...outcome, ...(edits.length ? { edits } : {}) };
}
/** Records one revise round, whole or not at all: exactly one outcome for every open comment. A plan already recorded changes nothing. */
export function respond(store: Store, plan: { outcomes: Outcome[] }, texts: Texts): { recorded: string[]; unchanged: string[] } {
  return update(store, ({ state }) => {
    const { recorded, unchanged } = planned(state, plan.outcomes, new Set(pending(state).map((comment) => comment.id)), texts);
    return { events: recorded.length ? [{ type: 'responded', outcomes: recorded }] : [], result: { recorded: recorded.map((o) => o.id), unchanged } };
  });
}

const sameWords = (text: string): string => plain(text).replace(/[״“”„]/g, '"').replace(/[׳‘’]/g, "'");
/** True when `wide` makes the change of `narrow` and only quotes more words around it. */
function widens(wide: Edit, narrow: Edit): boolean {
  const [quote, replacement, small, made] = [wide.quote, wide.replacement, narrow.quote, narrow.replacement].map(sameWords);
  return hitsOf(quote, small).some((at) => replacement === quote.slice(0, at) + made + quote.slice(at + small.length));
}
/** An edit the author rejected before: the same words changed to the same words, wherever they stand now; in the same comment or place also with more or fewer words quoted around the change. */
export function wasRejected(state: ReviewState, comment: string, edit: Edit): boolean {
  return state.rejected.some((old) => (sameWords(old.quote) === sameWords(edit.quote) && sameWords(old.replacement) === sameWords(edit.replacement))
    || ((old.comment === comment || (old.part === edit.part && Math.abs(old.p - edit.p) <= limits.neighbourParagraphs)) && (widens(edit, old) || widens(old, edit))));
}

type Span = { id: string; place: string; start: number; end: number; quote: string; replacement: string };
function spansOf(id: string, edits: Edit[], texts: Texts): Span[] {
  return edits.flatMap((edit) => {
    const at = locate(texts.own, edit);
    return isRefusal(at) ? [] : [{ id, place: placeKey(edit.part, edit.p), start: at.found.start, end: at.found.end, quote: edit.quote, replacement: edit.replacement }];
  });
}
export type Problem = { id: string; code: string; reason: string };
/** The responder's answer, one comment at a time: the outcomes that can be used, and why each other one cannot. `kept` are outcomes already accepted, which new edits must not overlap. */
export function checkPlan(state: ReviewState, answer: unknown, asked: string[], texts: Texts, kept: Outcome[] = []): { good: Outcome[]; bad: Problem[] } {
  const rows = typeof answer === 'object' && answer !== null && Array.isArray((answer as { outcomes?: unknown }).outcomes) ? (answer as { outcomes: unknown[] }).outcomes : undefined;
  const good: Outcome[] = []; const bad: Problem[] = [];
  const spans = kept.flatMap((outcome) => spansOf(outcome.id, outcome.edits ?? [], texts));
  // the author's own comments first, so when two edits overlap theirs is the one that stays
  const order = [...asked].sort((a, b) => Number(state.comments.get(b)?.reviewer === 'author') - Number(state.comments.get(a)?.reviewer === 'author'));
  for (const id of order) {
    const refuse = (code: string, reason: string): void => { bad.push({ id, code, reason }); };
    if (!rows) { refuse('no-answer', 'the answer is not one JSON object with a list of outcomes'); continue; }
    const mine = rows.filter((row) => typeof row === 'object' && row !== null && (row as { id?: unknown }).id === id);
    if (mine.length !== 1) { refuse(mine.length ? 'twice' : 'no-answer', mine.length ? 'this comment has more than one outcome' : 'this comment has no outcome'); continue; }
    const problems = shapeProblems('outcome', mine[0]);
    if (problems.length) { refuse('bad-shape', problems.slice(0, 5).join('; ')); continue; }
    const outcome = mine[0] as Outcome;
    if (outcome.outcome === 'suggest' && outcome.touchesCitation === undefined) { refuse('bad-shape', 'a suggestion needs touchesCitation, true or false'); continue; }
    const checked = checkOutcome(outcome, texts);
    if (isRefusal(checked)) { refuse(checked.code, checked.message); continue; }
    const again = checked.edits?.find((edit) => wasRejected(state, id, edit));
    if (again) { refuse('rejected-before', `the author already rejected this change: "${again.quote}" to "${again.replacement}"`); continue; }
    const own = spansOf(id, checked.edits ?? [], texts);
    const same = (a: Span, b: Span): boolean => a.place === b.place && a.start === b.start && a.end === b.end && a.replacement === b.replacement;
    const clash = own.find((a, i) => [...spans, ...own.slice(0, i)].some((b) => a.place === b.place && a.start < b.end && b.start < a.end && !(same(a, b) && a.id !== b.id)));
    if (clash) { refuse('overlap', `the edit of "${clash.quote}" overlaps another edit of the plan`); continue; }
    spans.push(...own);
    good.push(checked);
  }
  return { good, bad };
}
/** A paragraph as it would read with every suggestion that touches it, and the comments those suggestions answer. */
export type ToAudit = { row: Paragraph; ids: string[] };
/** The paragraphs that are checked against the sources before these outcomes are written. Suggestions of one paragraph are read together, on top of
 * the ones still waiting in Word, which the text already holds. A paragraph is checked when it rests on a source as it is, with any one of the
 * suggestions, or with all of them; the model's own flag can only add a check. */
export function toAudit(outcomes: Outcome[], texts: Texts): ToAudit[] {
  const places = new Map<string, { edits: Edit[]; ids: string[]; flagged: boolean; versions: Paragraph[] }>();
  for (const { id, outcome, edits = [], touchesCitation } of outcomes) {
    if (outcome !== 'suggest') continue;
    for (const version of proposedParagraphs(edits, texts)) {
      const key = placeKey(version.part, version.p);
      const place = places.get(key) ?? { edits: [], ids: [], flagged: false, versions: [texts.own.get(key) as Paragraph] };
      place.edits.push(...edits.filter((edit) => placeKey(edit.part, edit.p) === key));
      place.ids.push(id);
      place.versions.push(version);
      if (touchesCitation) place.flagged = true;
      places.set(key, place);
    }
  }
  return [...places.values()].flatMap(({ edits, ids, flagged, versions }) => {
    const [row] = proposedParagraphs(edits, texts);
    return flagged || [...versions, row].some(restsOnSource) ? [{ row, ids }] : [];
  });
}
/** The paragraphs these edits touch, as they would read with all of them; the same edit twice counts once. */
export function proposedParagraphs(edits: Edit[], texts: Texts): Paragraph[] {
  const spans = [...new Map(spansOf('', edits, texts).map((span) => [JSON.stringify([span.place, span.start, span.end, span.replacement]), span])).values()];
  return [...new Set(spans.map((span) => span.place))].map((place) => {
    const paragraph = texts.own.get(place) as Paragraph;
    const text = spans.filter((span) => span.place === place).sort((a, b) => b.start - a.start).reduce((now, span) => now.slice(0, span.start) + span.replacement + now.slice(span.end), paragraph.text);
    return { ...paragraph, text };
  });
}

/** Every change the plugin ever offered in this article, by a reviewer or by revise, whatever became of it. */
export function changesOffered(store: Store): Pick<Edit, 'quote' | 'replacement'>[] {
  return readEvents(store.folder).events.flatMap((event) => event.type === 'added' ? ownEdit(event.comment) : event.type === 'responded' ? event.outcomes.flatMap((outcome) => outcome.edits ?? []) : []);
}

export function fileRef(store: Store, path: string): FileRef {
  const full = resolve(store.project, path);
  if (!existsSync(full)) throw fail(`there is no file ${path}`);
  if (splitName(full).stem !== splitName(store.article).stem) throw fail(`${basename(full)} is not a file of this article`);
  return { path: relativeTo(store.project, full), sha256: sha256(readFileSync(full)), round: splitName(full).round };
}
export const sameFile = (a: FileRef | null, b: FileRef): boolean => a !== null && a.path === b.path && a.sha256 === b.sha256;
const sameAnchor = (comment: StoredComment, anchor: Anchor): boolean => (['part', 'p', 'quote', 'prefix', 'suffix', 'occurrence', 'textHash'] as const).every((key) => comment[key] === anchor[key])
  && (['part', 'p', 'quote', 'occurrence', 'textHash'] as const).every((key) => comment.secondQuote?.[key] === anchor.secondQuote?.[key]);
/** Finds every live comment again in changed text. `inWord` gives the place where Word itself holds a comment now, `rewritten` what our own suggestions changed. */
function anchorEvents(state: ReviewState, texts: Texts, { inWord, rewritten }: { inWord?: Map<string, Anchor>; rewritten?: Rewritten } = {}): EventBody[] {
  const events: EventBody[] = [];
  for (const comment of state.comments.values()) {
    if (!['open', 'answered', 'needs-author', 'doubted', 'orphaned'].includes(comment.status)) continue;
    const inThread = comment.wordId !== undefined; const second = comment.secondQuote;
    let anchor: Anchor | null | undefined = rewritten && carriedComment(comment, rewritten, texts);
    if (!anchor) {
      if (!wordsOf(comment) && !inWord?.has(comment.id)) continue; // a comment of the author that marks no words
      const first = inThread ? placeInWord(comment, texts, inWord?.get(comment.id)) : findWords(comment, comment.part, texts.own, comment.p ?? Infinity);
      const other = second && secondNow(second, texts);
      // in Word the thread itself is the place, and a comment whose words our own suggestion took out waits for the author to decide on that
      if (first && (other !== null || inThread)) anchor = { ...first, ...(second ? { secondQuote: other ?? second } : {}) };
      else anchor = comment.quote || comment.status === 'orphaned' ? null : undefined;
    }
    if (anchor === undefined) continue;
    if (anchor === null) { if (comment.status === 'open') events.push({ type: 'anchor', comment: comment.id, anchor: null }); }
    else if (comment.status === 'orphaned' || !sameAnchor(comment, anchor)) events.push({ type: 'anchor', comment: comment.id, anchor });
  }
  return events;
}
const orphanedBy = (events: EventBody[]): string[] => events.flatMap((event) => event.type === 'anchor' && event.anchor === null ? [event.comment] : []);

/** The article went on from another Word file than the one a new copy was made from. */
export class MovedOn extends Error {}
const movedOn = (current: FileRef, read: string, command: string): MovedOn => new MovedOn(`ERROR ${command}: ${current.path === read ? `${read} was changed after it was read` : `the article is now in ${current.path}, a newer file than ${read}, which was read`}. Nothing was written. Run ${command === 'revise' ? '/academic-writer:write revise' : 'this'} again from the start, so that nothing you did there is left out.`);
/** Refuses when the article has gone on in another file than the one that was read. */
export function requireSameFile(store: Store, read: string, command: string): void {
  const { file } = loadState(store);
  if (file && file.path !== relativeTo(store.project, read)) throw movedOn(file, read, command);
}
/** Refuses to go on from a Word file that is not the current one of the review, by path and content. `sha256` is what was read, when that was earlier. */
export function requireCurrent(store: Store, word: string, command: string, sha256?: string): void {
  const { file } = loadState(store);
  const read = fileRef(store, word);
  if (file && !sameFile(file, { ...read, sha256: sha256 ?? read.sha256 })) throw movedOn(file, read.path, command);
}
function stillFrom(state: ReviewState, from: FileRef | undefined): void {
  if (from && state.file && !sameFile(state.file, from)) throw movedOn(state.file, from.path, 'review');
}
function writtenFile(store: Store, applied: ApplyResult): FileRef {
  if (!applied.wrote || !applied.out) throw fail(`no Word file was written${applied.error ? `: ${applied.error}` : ''}`);
  const file = fileRef(store, applied.out);
  if (applied.sha256 !== file.sha256) throw fail(`${basename(file.path)} changed after it was written`);
  return file;
}
function refuseUnknown(state: ReviewState, applied: ApplyResult): void {
  const unknown = [...applied.written, ...applied.skipped].map((item) => item.id).filter((id) => !state.comments.has(id));
  if (unknown.length) throw fail(`the result names comments that are not in this review: ${[...new Set(unknown)].join(', ')}`);
}
/** What the edits that were written changed: those of this round's outcomes, and those that came with the comments themselves. */
function rewrittenBy(state: ReviewState, applied: ApplyResult, before: Texts | undefined, outcomes: Outcome[] = []): { rewritten?: Rewritten } {
  if (!before) return {};
  const edits = applied.written.filter((item) => item.revisionIds.length).flatMap(({ id }) => outcomes.find((outcome) => outcome.id === id)?.edits ?? (state.comments.has(id) ? ownEdit(state.comments.get(id)!) : []));
  return { rewritten: { before, edits } };
}
/** Records one revise round and the Word file that carries it, in one step, so neither is ever there without the other. `before` is the text the plan was made for, `now` the text of the new file; both are absent from Word when nothing could be written there.
 * Without `before` the outcomes were checked by the command that was stopped. `made` names the file the new one was made from, with its text (`was`) when there is no `before`, and the new one as it was written, when the author may have worked in it since. */
export function recordRevision(store: Store, outcomes: Outcome[], before: Texts | undefined, applied: ApplyResult, now?: Texts, made: { from?: FileRef; file?: FileRef; was?: Texts } = {}): { file: FileRef | null; orphaned: string[] } {
  const file = applied.wrote ? made.file ?? writtenFile(store, applied) : null;
  return update(store, ({ state, after }) => {
    stillFrom(state, made.from);
    refuseUnknown(state, applied);
    const open = outcomes.filter(({ id }) => state.comments.get(id)?.status === 'open');
    const recorded = before ? planned(state, outcomes, new Set(open.map(({ id }) => id)), before).recorded : open;
    const events: EventBody[] = recorded.length ? [{ type: 'responded', outcomes: recorded }] : [];
    if (file) {
      events.push({ type: 'marked', file, written: applied.written, skipped: applied.skipped });
      if (now) events.push(...anchorEvents(after(events), now, rewrittenBy(state, applied, before ?? made.was, recorded)));
    }
    return { events, result: { file, orphaned: orphanedBy(events) } };
  });
}
/** The current Word file has another name now. The content on record stays the one that was read, so whoever compares it with the file sees what the author did there since. */
export function renamedFile(store: Store, path: string): void {
  update(store, ({ state }) => {
    if (!state.file) return { events: [], result: undefined };
    const file: FileRef = { ...state.file, path: relativeTo(store.project, path), round: splitName(path).round };
    return { events: sameFile(state.file, file) ? [] : [{ type: 'file', file }], result: undefined };
  });
}
/** The article goes on from an earlier Word file: every comment is again as it was while that file was the current one. False when the review never recorded that file. */
export function returnTo(store: Store, path: string): boolean {
  const file = fileRef(store, path);
  return update(store, ({ events }) => {
    const opens = events.map((event) => event.type === 'file' || event.type === 'marked' || event.type === 'returned' ? event.file.path : undefined);
    const last = opens.lastIndexOf(file.path);
    if (last < 0) return { events: [], result: false };
    // the content on record is what was read of that file then: what the author did in it since is still to be read
    const { sha256: read } = (events[last] as { file: FileRef }).file;
    let until = opens.findIndex((other, i) => i > last && other !== undefined);
    until = (until < 0 ? events.length : until) - 1;
    // the outcomes that were recorded together with the next file belong to that file
    if (until > last && until < events.length - 1 && events[until].type === 'responded') until -= 1;
    return { events: [{ type: 'returned', to: events[until].id, file: { ...file, sha256: read } }], result: true };
  });
}

/** Records what docx_review.py apply wrote; its output becomes the current file. `texts` is its text, and `was` the text of the file it was made from. */
export function markApplied(store: Store, applied: ApplyResult, texts?: Texts, from?: FileRef, was?: Texts): { file: FileRef; written: number; skipped: number; orphaned: string[] } {
  const file = writtenFile(store, applied);
  return update(store, ({ state, events: past, after }) => {
    stillFrom(state, from);
    refuseUnknown(state, applied);
    const before = past.some((event) => event.type === 'marked' && sameFile(event.file, file));
    const events: EventBody[] = before ? [] : [{ type: 'marked', file, written: applied.written, skipped: applied.skipped }];
    if (texts && !before) events.push(...anchorEvents(after(events), texts, rewrittenBy(state, applied, was)));
    return { events, result: { file, written: applied.written.length, skipped: applied.skipped.length, orphaned: orphanedBy(events) } };
  });
}
/** Makes a Word file the current one without reading what the author did in it: only for a file somebody just read. A file with a content the store never saw is read with `importRead`. */
export function markFile(store: Store, path: string, texts?: Texts): { file: FileRef; orphaned: string[] } {
  const file = fileRef(store, path);
  return update(store, ({ state }) => {
    const events: EventBody[] = sameFile(state.file, file) ? [] : [{ type: 'file', file }];
    if (texts) events.push(...anchorEvents(state, texts));
    return { events, result: { file, orphaned: orphanedBy(events) } };
  });
}
type Verdict = { id: string; verdict: 'keep' | 'doubt'; reason: string };
export function markVerdicts(store: Store, verdicts: Verdict[]): { doubted: string[]; kept: string[] } {
  return update(store, ({ state }) => {
    const events: EventBody[] = []; const doubted: string[] = []; const kept: string[] = [];
    const last = new Map(verdicts.map((verdict) => [verdict.id, verdict]));
    const unknown = [...last.keys()].filter((id) => !state.comments.has(id));
    if (unknown.length) throw fail(`no such comment: ${unknown.join(', ')}`);
    for (const { id, verdict, reason } of last.values()) {
      const status = state.comments.get(id)?.status;
      (verdict === 'doubt' ? doubted : kept).push(id);
      if (verdict === 'doubt' && status === 'open') events.push({ type: 'status', comment: id, status: 'doubted', reason });
      if (verdict === 'keep' && status === 'doubted') events.push({ type: 'status', comment: id, status: 'open' });
    }
    return { events, result: { doubted, kept } };
  });
}
export function markReviewer(store: Store, run: Omit<ReviewerRun, 'ts'>): void {
  update(store, () => ({ events: [{ type: 'reviewer', ...run }], result: undefined }));
}

/** The author's decision on a suggestion that still waits for one, as a status. */
function decided(comment: StoredComment, decision: Decision | undefined): { status: CommentStatus; reason?: string } | undefined {
  if (!decision || decision === 'pending' || !['suggested', 'answered', 'needs-author', 'declined'].includes(comment.status)) return undefined;
  if (decision === 'accepted' || decision === 'rejected') return { status: decision };
  return { status: 'resolved', reason: decision === 'mixed' ? MIXED : BY_HAND };
}
const overall = (states: (string | undefined)[]): Decision => states.some((one) => !one || one === 'pending') ? 'pending'
  : states.includes('accepted') && states.includes('rejected') ? 'mixed' : states.includes('changed') ? 'changed' : states[0] as Decision;
/** What the author decided about the suggestion a comment has now, the ones settled before it left out. */
export function decisionOf(state: ReviewState, id: string): Decision | undefined {
  const edits = (state.written.get(id) ?? []).filter((edit) => !edit.earlier);
  return edits.length ? overall(edits.map((edit) => edit.state)) : undefined;
}

/** The words of `now` that are not in `was`: what somebody typed into a comment. */
function typedInto(was: string, now: string): string {
  const a = plain(was).split(' '); const b = now.replace(INVISIBLE_ALL, '').split(/\s+/u).filter(Boolean);
  const key = b.map((word) => plain(word));
  const lcs = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i -= 1) for (let j = b.length - 1; j >= 0; j -= 1) lcs[i]![j] = a[i] === key[j] ? lcs[i + 1]![j + 1]! + 1 : Math.max(lcs[i + 1]![j]!, lcs[i]![j + 1]!);
  const runs: string[][] = []; let i = 0; let j = 0; let open = false;
  while (j < b.length) {
    if (i < a.length && a[i] === key[j]) { i += 1; j += 1; open = false; }
    else if (i < a.length && lcs[i + 1]![j]! >= lcs[i]![j + 1]!) i += 1;
    else { if (!open) runs.push([]); runs[runs.length - 1]!.push(b[j]!); open = true; j += 1; }
  }
  return runs.map((run) => run.join(' ')).join(' ... ');
}
const SOMEBODY = 'Author';
/** Which stored reply each reply of the file is, also when its text or its number changed: by number, then by author, date and text, then by our own text, and last by author and date when only one of each is left. */
function pairReplies(known: Reply[], there: Thread['replies']): Map<number, number> {
  const pairs = new Map<number, number>(); const used = new Set<number>();
  const pass = (fits: (k: Reply, r: Thread['replies'][number]) => boolean, only = false): void => there.forEach((reply, i) => {
    if (pairs.has(i)) return;
    const free = known.flatMap((one, at) => !used.has(at) && fits(one, reply) ? [at] : []);
    if (!free.length || (only && (free.length > 1 || there.filter((other, n) => !pairs.has(n) && fits(known[free[0]!]!, other)).length > 1))) return;
    pairs.set(i, free[0]!); used.add(free[0]!);
  });
  const text = (one: Reply): string => plain(one.wordBody ?? one.body);
  pass((k, r) => Boolean(r.paraId) && k.paraId?.toUpperCase() === r.paraId?.toUpperCase());
  pass((k, r) => k.author === r.author && (k.date ?? null) === r.date && text(k) === plain(r.body));
  pass((k, r) => k.own && text(k) === plain(r.body));
  pass((k, r) => k.author === r.author && r.date !== null && k.date === r.date, true);
  return pairs;
}
const UNDECIDED: CommentStatus[] = ['open', 'answered', 'needs-author', 'declined', 'doubted', 'orphaned'];

/** Reads back what the author did in Word: new comments, replies, resolved threads, accepted and rejected suggestions. Doing it twice changes nothing. */
export function importRead(store: Store, read: ReadResult, texts: Texts, path?: string): { added: string[]; replies: number; changed: string[]; orphaned: string[] } {
  return update(store, ({ state, after }) => {
    const from = path ?? state.file?.path;
    if (!from) throw fail('--file is required the first time');
    const file = fileRef(store, from);
    if (file.sha256 !== read.sha256) throw fail(`${basename(file.path)} changed after it was read: read it again`);
    const events: EventBody[] = sameFile(state.file, file) ? [] : [{ type: 'file', file }];
    const added: string[] = []; const changed: string[] = []; let replies = 0;
    const setStatus = (id: string, next: { status: CommentStatus; reason?: string }): void => { events.push({ type: 'status', comment: id, ...next }); changed.push(id); };
    const all = [...state.comments.values()];
    const decisions = new Map(read.suggestions.map((item) => {
      const edits = state.written.get(item.id) ?? [];
      if (!item.edits || item.edits.length !== edits.length) return [item.id, item.state] as const;
      const states = edits.map((edit, i) => edit.state ?? (item.edits![i] === 'pending' ? undefined : item.edits![i] as Settled));
      if (states.some((now, i) => now !== edits[i]!.state)) events.push({ type: 'decided', comment: item.id, states: states.map((now) => now ?? null) });
      return [item.id, overall(states.filter((_, i) => !edits[i]!.earlier))] as const;
    }));
    const inWord = new Map<string, Anchor>(); const matched = new Set<string>();
    for (const thread of read.threads) {
      const free = all.filter((c) => c.reviewer === 'author' && !matched.has(c.id));
      const known = (thread.id ? state.comments.get(thread.id) : undefined) ?? free.find((c) => thread.paraId !== null && c.paraId === thread.paraId)
        ?? free.find((c) => c.author === thread.author && (c.date ?? null) === thread.date && plain(c.body) === plain(thread.body) && [c, ...(c.was ?? [])].some((words) => words.quote === thread.quote));
      const at = thread.p === null || !thread.quote ? undefined : locate(texts.own, { part: thread.part, p: thread.p, quote: thread.quote, occurrence: thread.occurrence ?? 1 });
      const text = thread.p === null ? undefined : texts.own.get(placeKey(thread.part, thread.p))?.text;
      const anchor: Anchor = at && !isRefusal(at) ? anchorAt(at)
        : { part: thread.part, p: thread.p, quote: thread.quote, prefix: '', suffix: '', occurrence: thread.occurrence ?? 1, textHash: text === undefined ? '' : hashText(text) };
      const pairs = pairReplies(known?.replies ?? [], thread.replies);
      const written = thread.replies.filter((reply, i) => !reply.own && !pairs.has(i)).map(({ wordId, paraId, author, date, body }): Reply => ({ wordId, paraId, author, date, body, own: false }));
      if (!known) {
        const id = commentId('author', thread.author, thread.date, plain(thread.body), thread.quote, anchor.occurrence, anchor.textHash);
        if (state.comments.has(id) || added.includes(id)) continue;
        added.push(id);
        events.push({ type: 'added', comment: {
          id, reviewer: 'author', kind: 'problem', category: 'comment', severity: 'medium', ...anchor, body: thread.body, author: thread.author, date: thread.date,
          wordId: thread.wordId, paraId: thread.paraId, parent: null, wordResolved: thread.resolved, status: thread.resolved ? 'resolved' : 'open', rounds: 0, replies: written,
        } });
        continue;
      }
      matched.add(known.id);
      if (thread.p !== null && thread.part === known.part) inWord.set(known.id, anchor);
      // the place of the author's own comment is followed also when it is settled
      const own = known.reviewer === 'author' ? placeInWord(known, texts, inWord.get(known.id)) : undefined;
      if (own && (wordsOf(known) || thread.p !== null) && !sameAnchor(known, own)) events.push({ type: 'anchor', comment: known.id, anchor: own });
      const fresh = written.filter((reply) => !hasReply(known, reply));
      let rewritten = false;
      /** Another text than the one last seen: the author's own is taken over, and words typed into ours are the author's answer to it. */
      const compareText = (one: { own: boolean; body: string; wordBody?: string }, body: string, reply?: number): void => {
        const was = one.wordBody ?? one.body;
        if (sameText(body, was) || (!one.own && !body.trim())) return;
        events.push({ type: 'edited', comment: known.id, ...(reply === undefined ? {} : { reply }), body });
        if (!one.own) { rewritten = true; return; }
        // a copy from before the text in Word was recorded can hold more of ours than the comment itself
        const typed = reply === undefined && one.wordBody === undefined && plain(body).includes(plain(was)) ? '' : typedInto(bare(was), body);
        if (typed) fresh.push({ author: SOMEBODY, date: null, body: typed, own: false });
      };
      compareText({ own: known.reviewer !== 'author', body: known.body, ...(known.wordBody === undefined ? {} : { wordBody: known.wordBody }) }, thread.body);
      pairs.forEach((at, i) => compareText(known.replies[at]!, thread.replies[i]!.body, at));
      for (const reply of fresh) events.push({ type: 'reply', comment: known.id, reply });
      replies += fresh.length;
      const decision = decisions.get(known.id);
      const verdict = state.decided.has(known.id) ? undefined : decided(known, decision);
      if (thread.resolvedUnknown && known.wordResolved) events.push({ type: 'unlinked', comment: known.id });
      // a new reply is always answered; words changed in a thread that the author closed are not
      if (fresh.length || (rewritten && (!thread.resolved || known.wordResolved)) || (!thread.resolved && known.wordResolved && !thread.resolvedUnknown)) {
        if (verdict) events.push({ type: 'status', comment: known.id, ...verdict });
        setStatus(known.id, { status: 'open', ...(fresh.length ? {} : !rewritten ? { reason: 'opened again in Word' } : thread.resolved ? { reason: REWRITTEN } : {}) });
      } else if (verdict) setStatus(known.id, verdict);
      else if (threadGone(known)) setStatus(known.id, { status: 'open' });
      // a mark of resolved never closes a reply that got no answer yet
      else if (thread.resolved && !unansweredReply(known) && known.reason !== REWRITTEN && (UNDECIDED.includes(known.status) || (known.status === 'suggested' && decision === undefined))) setStatus(known.id, { status: 'resolved', reason: 'resolved in Word' });
    }
    // a comment whose thread is gone, or that never had one, can still have a suggestion that was decided
    for (const comment of all) {
      if (matched.has(comment.id)) continue;
      // comments that were written as one thread are found there by one of them
      const sharing = comment.paraId ? all.find((c) => matched.has(c.id) && c.paraId === comment.paraId) : undefined;
      const place = sharing && inWord.get(sharing.id);
      if (place && place.part === comment.part) inWord.set(comment.id, place);
      const verdict = state.decided.has(comment.id) ? undefined : decided(comment, decisions.get(comment.id));
      if (verdict) setStatus(comment.id, verdict);
      else if (read.missing.includes(comment.id) && UNDECIDED.includes(comment.status)) {
        // deleting a passage takes its comments along; what the author said there still gets an answer. Deleting only the comment closes it.
        const asks = unansweredReply(comment) || (comment.status === 'open' && comment.reviewer === 'author' && !comment.replies.length);
        const still = findWords(comment, comment.part, texts.own, comment.p ?? Infinity);
        // a whole paragraph that reads the same elsewhere is not proof that this one is still there
        const stands = still !== null && (still.p === comment.p || (still.prefix + still.suffix).trim() !== '');
        if (!asks || !wordsOf(comment) || stands) setStatus(comment.id, { status: 'resolved', reason: 'removed in Word' });
        else if (!threadGone(comment)) setStatus(comment.id, { status: 'open', reason: THREAD_GONE });
      }
    }
    // what the author rejected is remembered for good, whatever happens to the comment later
    for (const item of read.suggestions) {
      const known = state.rejected.filter((old) => old.comment === item.id);
      const edits = (state.written.get(item.id) ?? []).filter((edit, i) => (item.edits?.[i] ?? item.state) === 'rejected'
        && !known.some((old) => old.quote === edit.quote && old.replacement === edit.replacement && old.p === edit.p && old.occurrence === edit.occurrence));
      if (edits.length) events.push({ type: 'rejected', comment: item.id, edits: edits.map(({ part, p, quote, occurrence, replacement, prefix, suffix }) => ({ part, p, quote, occurrence, replacement, prefix, suffix })) });
    }
    events.push(...anchorEvents(after(events), texts, { inWord }));
    return { events, result: { added, replies, changed, orphaned: orphanedBy(events) } };
  });
}

/** What the store has written to Word, for docx_review.py read. */
export function knownForRead(state: ReviewState): unknown[] {
  return [...state.comments.values()].filter((c) => c.wordId !== undefined || c.revisionIds?.length).map((c) => {
    return {
      id: c.id, reviewer: c.reviewer, author: c.author ?? '', date: c.date ?? null, wordId: c.wordId ?? null, paraId: c.paraId ?? null, body: c.wordBody ?? c.body,
      replies: c.replies.flatMap((r) => r.wordId ? [{ wordId: r.wordId, paraId: r.paraId ?? null, own: r.own, author: r.author, date: r.date ?? null, body: r.wordBody ?? r.body }] : []), revisionIds: c.revisionIds ?? [],
      ...(c.revisionAuthor ? { revisionAuthor: c.revisionAuthor } : {}), ...(c.revisionDate ? { revisionDate: c.revisionDate } : {}), edits: (state.written.get(c.id) ?? []).map(({ earlier: _, ...edit }) => edit),
    };
  });
}

export type Status = {
  folder: string; file: (FileRef & { exists: boolean; matches: boolean }) | null; nextFile: string; total: number; open: number;
  byStatus: Record<string, number>; byReviewer: Record<string, Record<string, number>>; orphaned: { id: string; reviewer: Reviewer; part: string; p: number | null }[];
  reviewers: ReviewerRun[]; unfinished: { reviewer: Reviewer; chapter?: string }[]; reviseRounds: number; unreadableLines: number;
};
export function statusOf(store: Store): Status {
  const { events, unreadable } = readEvents(store.folder);
  const state = computeState(events);
  const byStatus: Status['byStatus'] = {}; const byReviewer: Status['byReviewer'] = {};
  for (const { reviewer, status } of state.comments.values()) {
    byStatus[status] = (byStatus[status] ?? 0) + 1;
    const mine = byReviewer[reviewer] ??= { total: 0 };
    mine.total += 1; mine[status] = (mine[status] ?? 0) + 1;
  }
  const current = state.file && resolve(store.project, state.file.path);
  const exists = current !== null && existsSync(current);
  const runs = [...state.reviewers.values()];
  return {
    folder: relativeTo(store.project, store.folder),
    file: state.file && { ...state.file, exists, matches: exists && sha256(readFileSync(current)) === state.file.sha256 },
    nextFile: relativeTo(store.project, nextReviewFile(store.project, store.article, state.file)),
    total: state.comments.size, open: pending(state).length, byStatus, byReviewer,
    orphaned: [...state.comments.values()].filter((c) => c.status === 'orphaned').map(({ id, reviewer, part, p }) => ({ id, reviewer, part, p })),
    reviewers: runs, unfinished: runs.filter((run) => run.state !== 'finished').map(({ reviewer, chapter }) => ({ reviewer, ...(chapter === undefined ? {} : { chapter }) })),
    reviseRounds: state.reviseRounds, unreadableLines: unreadable,
  };
}

// ---------------------------------------------------------------- command line

function readText(path: string): string {
  try { return readFileSync(path, 'utf8').replace(/^\uFEFF/, ''); } catch { throw fail(`cannot read ${path}`); }
}
function readJson(path: string): unknown {
  try { return JSON.parse(readText(path)); } catch (error) { throw error instanceof SyntaxError ? fail(`${path} is not valid JSON`) : error; }
}
/** The dump of docx_review.py, one object per line; a JSON array is read too. */
export function readParagraphs(path: string): Paragraph[] {
  const text = readText(path);
  let rows: unknown;
  try { rows = text.trimStart().startsWith('[') ? JSON.parse(text) : text.split('\n').filter((line) => line.trim()).map((line): unknown => JSON.parse(line)); } catch { throw fail(`${path} is not a paragraph dump`); }
  if (!Array.isArray(rows) || !rows.length) throw fail(`${path} has no paragraphs`);
  return rows.map((row) => parseShape<Paragraph>('paragraph', row, `a line of ${basename(path)}`));
}

const USAGE = `expected aw comments <command> --article <file.docx or file.md>, one of:
  add      --comments <json> --paragraphs <dump> [--paragraphs-for <file>=<dump> ...] [--reviewer <name>]
  list     [--open] [--known] [--status a,b] [--reviewer <name>]
  respond  --plan <json> --paragraphs <dump>
  mark     --result <json> [--paragraphs <dump>]
  mark     --verdicts <json>
  mark     --reviewer <name> --state started|finished|failed [--chapter <id>] [--reason <text>]
  import   --read <json> --paragraphs <dump> [--file <docx>]
  status`;

/** Exit codes: 0 done, 2 refused or a bad call, 4 some comments were refused and the rest were added. */
export function runCommentsCli(args: string[], project: string = projectDirOr()): number {
  try {
    const value = (name: string): string | undefined => {
      const i = args.indexOf(name);
      if (i < 0) return undefined;
      const got = args[i + 1];
      if (!got || got.startsWith('--')) throw fail(`${name} needs a value\n${USAGE}`);
      return got;
    };
    const need = (name: string): string => { const got = value(name); if (!got) throw fail(`${name} is required\n${USAGE}`); return got; };
    const print = (result: unknown): void => { process.stdout.write(`${JSON.stringify(result, null, 2)}\n`); };
    const command = args[0] ?? '';
    if (!['add', 'list', 'respond', 'mark', 'import', 'status'].includes(command)) throw fail(USAGE);
    const store = openStore(project, need('--article'));
    const reviewer = value('--reviewer') as Reviewer | undefined;
    if (reviewer !== undefined && !defs.reviewer.enum.includes(reviewer)) throw fail(`--reviewer must be one of ${defs.reviewer.enum.join(', ')}`);
    const readTexts = (path: string): Texts => {
      const others: Record<string, Paragraph[]> = {};
      args.forEach((arg, i) => {
        if (arg !== '--paragraphs-for') return;
        const pair = args[i + 1] ?? ''; const cut = pair.lastIndexOf('=');
        if (cut < 1 || cut === pair.length - 1) throw fail('--paragraphs-for needs <file>=<dump>');
        others[pair.slice(0, cut)] = readParagraphs(pair.slice(cut + 1));
      });
      return textsOf(readParagraphs(path), others);
    };
    const maybeTexts = (): Texts | undefined => { const path = value('--paragraphs'); return path ? readTexts(path) : undefined; };
    if (command === 'add') {
      const comments = readJson(need('--comments'));
      if (!Array.isArray(comments)) throw fail('--comments must be a JSON array');
      const result = addComments(store, comments, readTexts(need('--paragraphs')), reviewer);
      print(result);
      return result.refused.length ? 4 : 0;
    }
    if (command === 'list') {
      const state = loadState(store);
      if (args.includes('--known')) { print(knownForRead(state)); return 0; }
      const wanted = value('--status')?.split(',').map((name) => name.trim());
      if (wanted?.some((name) => !defs.status.enum.includes(name))) throw fail(`--status must be from ${defs.status.enum.join(', ')}`);
      print((args.includes('--open') ? pending(state) : [...state.comments.values()]).filter((c) => (!wanted || wanted.includes(c.status)) && (!reviewer || c.reviewer === reviewer)));
      return 0;
    }
    if (command === 'respond') {
      print(respond(store, parseShape('responderPlan', readJson(need('--plan')), 'the plan'), readTexts(need('--paragraphs'))));
      return 0;
    }
    if (command === 'mark') {
      if (value('--result')) print(markApplied(store, parseShape('applyResult', readJson(need('--result')), 'the result'), maybeTexts()));
      else if (value('--verdicts')) print(markVerdicts(store, parseShape<{ verdicts: Verdict[] }>('checkerVerdicts', readJson(need('--verdicts')), 'the verdicts').verdicts));
      else {
        const state = need('--state'); const chapter = value('--chapter'); const reason = value('--reason');
        if (state !== 'started' && state !== 'finished' && state !== 'failed') throw fail('--state must be started, finished or failed');
        const run = { reviewer: need('--reviewer') as Reviewer, state, ...(chapter ? { chapter } : {}), ...(reason ? { reason } : {}) } as const;
        markReviewer(store, run);
        print(run);
      }
      return 0;
    }
    if (command === 'import') {
      print(importRead(store, parseShape('readResult', readJson(need('--read')), 'the read result'), readTexts(need('--paragraphs')), value('--file')));
      return 0;
    }
    print(statusOf(store));
    return 0;
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : 'ERROR comments: unknown failure'}\n`);
    return 2;
  }
}
