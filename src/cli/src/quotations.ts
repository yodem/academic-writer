// The one place that finds the quotations of a paragraph, for the code checks (review.ts) and for the store (comments.ts).
export type Span = [number, number];

const PAIRED: readonly RegExp[] = [/“[^“”„"״]*[”"״]/gu, /„[^“”„]*[“”]/gu, /«[^»]*»/gu, /‘[^‘’\n]*’/gu, /(?<=^|[\s(])'[^'\n]{2,}'(?=$|[\s.,;:!?)])/gu];
const HEBREW_LETTER = /[א-ת]/u;

/**
 * The quotations of a paragraph, their marks included. A straight `"` inside a word (רמב"ם) is an abbreviation; one glued
 * to a prefix (ב"תשורי") can be either, so every reading that pairs up counts. `open` is a straight mark with no partner.
 */
export function quotationsIn(text: string): { closed: Span[]; open?: number } {
  const closed: Span[] = [];
  for (const pattern of PAIRED) for (const match of text.matchAll(pattern)) closed.push([match.index, match.index + match[0].length]);
  const taken = (at: number): boolean => closed.some(([from, to]) => at === from || at === to - 1);
  const sure: number[] = []; const all: number[] = [];
  for (const match of text.matchAll(/["״”]/gu)) {
    const at = match.index;
    if (taken(at)) continue;
    const inWord = HEBREW_LETTER.test(text[at - 1] ?? '') && HEBREW_LETTER.test(text[at + 1] ?? '');
    const glued = inWord && /(?:^|[^א-ת"״'׳])[והבכלמש]{1,3}$/u.test(text.slice(0, at)) && HEBREW_LETTER.test(text[at + 2] ?? '');
    if (!inWord) sure.push(at);
    if (!inWord || glued) all.push(at);
  }
  const pair = (marks: number[]): void => { for (let i = 0; i + 1 < marks.length; i += 2) closed.push([marks[i]!, marks[i + 1]! + 1]); };
  const readings = [sure, all].filter((marks) => marks.length % 2 === 0);
  (readings.length ? readings : [sure]).forEach(pair);
  // the two readings often agree: each quotation once, in the order of the text
  const once = [...new Map(closed.map((span) => [span.join(), span])).values()].sort((a, b) => a[0] - b[0]);
  return { closed: once, ...(readings.length ? {} : { open: sure.at(-1)! }) };
}
