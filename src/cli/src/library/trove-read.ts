import { formatPageRanges } from './pages.ts';
import { LibraryError, type PageText } from './types.ts';

export type TroveBook = { pages: PageText[]; pageCount: number; version: number | null; title: string };

/** A guard on the loop, not a quality gate: the longest books need a few hundred calls. */
const MAX_READ_CALLS = 500;
/** The trove page grammar: a page, a range A-B, or a comma list mixing both. */
const PAGE_SPEC = /^\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$/u;

function record(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}
function whole(value: unknown): number | null { return typeof value === 'number' && Number.isInteger(value) ? value : null; }

/**
 * The one pagination loop over Trove's JSON page reads: a whole book or a list of pages. It yields the arguments of each call and
 * takes that call's output, so the synchronous and the asynchronous reader share it. Trove stops a read at about 20,000 bytes and names
 * the rest under `next`; a long page comes in parts. Every page asked for must arrive with every part exactly once, all from one version
 * of the book, or it throws: a short book is never returned.
 */
export function* troveRead(book: string, wanted: number[] | 'all', extra: string[] = []): Generator<string[], TroveBook, string> {
  const fail = (why: string): LibraryError => new LibraryError('parse', `ERROR library: ${why} while reading ${book}; nothing is returned rather than only part of it`);
  const read = (spec: string, part?: number): string[] => ['items', 'read', book, '--pages', spec, ...(part ? ['--part', String(part)] : []), '--json', ...extra];
  const only = wanted === 'all' ? undefined : new Set(wanted);
  const got = new Map<number, { text: string; part: number; parts: number }>();
  const asked = new Set<string>();
  // A whole book: page 1 comes first and says how many pages there are.
  let probe = wanted === 'all';
  let args = read(wanted === 'all' ? '1' : formatPageRanges(wanted));
  let pageCount = 0;
  let version: number | null = null;
  let title = '';
  for (let call = 0; ; call += 1) {
    if (call >= MAX_READ_CALLS) throw new LibraryError('too_large', `ERROR library: reading ${book} needed more than ${MAX_READ_CALLS} trove calls`);
    asked.add(args.join(' '));
    const raw = yield args;
    let item: Record<string, unknown> | undefined;
    try { const items = record(JSON.parse(raw))?.items; item = Array.isArray(items) ? record(items[0]) : undefined; }
    catch { throw fail('trove did not return JSON'); }
    if (!item) throw fail('trove returned no book');
    if (typeof item.id === 'string' && item.id !== book) throw fail(`trove answered with another book (${item.id})`);
    if (item.truncated === true || item.proRestricted === true) throw fail('trove gave only a preview');
    const count = whole(item.pageCount);
    if (count === null || count < 0) throw fail('trove did not say how many pages the book has');
    if (call === 0) { pageCount = count; version = whole(item.version); title = typeof item.title === 'string' ? item.title : ''; }
    else if (count !== pageCount || whole(item.version) !== version) throw fail('the book changed');
    for (const entry of Array.isArray(item.pages) ? item.pages : []) {
      const page = record(entry);
      const number = whole(page?.pageNum);
      if (!page || number === null || number < 1 || number > pageCount || typeof page.content !== 'string') throw fail('trove returned a page that is not in the book');
      if (only && !only.has(number)) continue;
      const part = whole(page.part) ?? 1;
      const parts = whole(page.parts) ?? 1;
      const have = got.get(number);
      if (part !== (have ? have.part + 1 : 1) || part > parts || (have && have.parts !== parts)) throw fail(`part ${part} of page ${number} came twice or out of order`);
      got.set(number, { text: `${have?.text ?? ''}${page.content}`, part, parts });
    }
    if (item.next !== undefined && item.next !== null) {
      const next = record(item.next);
      const spec = typeof next?.pages === 'string' ? next.pages : '';
      if (!PAGE_SPEC.test(spec)) throw fail('could not read the next page range trove named');
      const ranges = spec.split(',').map((piece) => { const [from, to] = piece.split('-').map(Number) as [number, number | undefined]; return { from, to: to ?? from }; });
      const hits: number[] = [];
      for (const range of ranges) for (let page = range.from; page <= Math.min(range.to, pageCount); page += 1) if (!only || only.has(page)) hits.push(page);
      if (hits.length) {
        const part = whole(next?.part);
        args = read(formatPageRanges(hits), part && hits[0] === ranges[0]?.from ? part : undefined);
        if (asked.has(args.join(' '))) throw fail(`trove named the same next range twice (${spec})`);
        continue;
      }
    }
    if (probe) {
      probe = false;
      const rest = Array.from({ length: pageCount }, (_, index) => index + 1).filter((page) => !got.has(page));
      if (rest.length) { args = read(formatPageRanges(rest)); continue; }
    }
    break;
  }
  const expected = wanted === 'all' ? Array.from({ length: pageCount }, (_, index) => index + 1) : [...new Set(wanted)].filter((page) => page <= pageCount).sort((a, b) => a - b);
  const missing = expected.filter((page) => { const have = got.get(page); return !have || have.part < have.parts; });
  if (missing.length) throw fail(`only ${expected.length - missing.length} of ${expected.length} pages arrived complete (missing ${formatPageRanges(missing)})`);
  return { pages: expected.map((page) => ({ page, text: got.get(page)?.text ?? '' })), pageCount, version, title };
}
