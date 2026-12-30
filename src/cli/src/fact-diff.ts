// What an edit did to the facts of a passage, found by code: numbers, years in Hebrew letters, quotations and citation marks.
// It does not read meaning: a dropped "not" or a number written as a word passes.
import { quotationsIn } from './quotations.ts';

export type Kind = 'numbers' | 'years' | 'quotations' | 'citations';
export type FactDiff = { changed: boolean; differences: { kind: Kind; removed: string[]; added: string[]; reordered?: true }[] };

const MARKER = /\[\^[^\]\n]+\]:?/gu;
/** A footnote definition line, or a footnote marker, or a parenthetical (inline references: "(כהן, עמ׳ 5)", "(שמות ב, ג)"). */
const CITATION = /^\[\^[^\]\n]+\]:.*$|\[\^[^\]\n]+\]|\([^()\n]*\)/gmu;
/** A Hebrew year (תשפ"ד, ה'תש"ף), a folio side (ע"ב) or a numeral with its geresh (י', ט"ו). Other abbreviations are left alone. */
const LETTERED = /(?<![\p{L}"'])(?:(?:ה')?ת[א-ת]{0,3}"[א-ת]|ע"[אב]|ט"[וז]|[י-צ]"[א-ט]|[א-ת]')(?![\p{L}"'])/gu;

/** Typed forms of one mark are the same mark: ״ and ", ׳ and '. */
const normal = (text: string): string => text.normalize('NFC').replace(/[״“”„]/gu, '"').replace(/[׳‘’]/gu, "'");

function facts(text: string): Record<Kind, string[]> {
  const citations = [...text.matchAll(CITATION)].map((m) => normal(m[0]));
  const body = text.replace(MARKER, ' ');
  const quotations = body.split('\n').flatMap((line) => {
    const { closed, open } = quotationsIn(line);
    const inner = closed.map(([from, to]) => line.slice(from + 1, to - 1));
    if (open !== undefined) inner.push(line.slice(open + 1));
    return inner.map((words) => normal(words).replace(/\s+/gu, ' ').trim());
  });
  return {
    numbers: body.match(/\d+(?:[.,:]\d+)*/gu) ?? [],
    // a Hebrew letter before the year is a prefix (בתשפ"ד), so it is taken off first
    years: normal(body).replace(/(?<![\p{L}])[ובלמשכ]{1,2}-?(?=(?:ה')?ת[א-ת]{1,3}"[א-ת])/gu, ' ').match(LETTERED) ?? [],
    quotations,
    citations,
  };
}

/** The entries of `from` that `other` does not hold, counting repeats. */
function missing(from: string[], other: string[]): string[] {
  const left = new Map<string, number>();
  for (const item of other) left.set(item, (left.get(item) ?? 0) + 1);
  return from.filter((item) => {
    const count = left.get(item) ?? 0;
    left.set(item, count - 1);
    return count <= 0;
  });
}

export function factDiff(before: string, after: string): FactDiff {
  const old = facts(before); const next = facts(after);
  const differences: FactDiff['differences'] = [];
  for (const kind of ['numbers', 'years', 'quotations', 'citations'] as const) {
    if (JSON.stringify(old[kind]) === JSON.stringify(next[kind])) continue;
    const removed = missing(old[kind], next[kind]); const added = missing(next[kind], old[kind]);
    differences.push({ kind, removed, added, ...(removed.length || added.length ? {} : { reordered: true as const }) });
  }
  return { changed: differences.length > 0, differences };
}
