// The one place that finds the quotations of a paragraph, for the code checks (review.ts) and for the store (comments.ts).
// When in doubt it protects more: a word wrongly protected costs one suggestion, a quotation wrongly left open can falsify a source.
export type Span = [number, number];

/** Marks typed for both ends of a quotation. A closing curly mark is among them because Hebrew typing uses it for both. */
const STRAIGHT = '"״”';
/** Opening marks with a form of their own, and the marks that properly close each. */
const PAIRS: Record<string, string> = { '“': '”', '„': '“”', '«': '»', '‘': '’' };
const letter = (char: string | undefined): boolean => /\p{L}/u.test(char ?? '');
const space = (char: string | undefined): boolean => char === undefined || /\s/u.test(char);

/**
 * The marks the author's typography rules ask for around these words (hebrew-editorial-conventions.md, "Quotes"; the same as `_quote_marks_for`
 * in typography_fixes.py): straight around Hebrew, curly around Latin script. Undefined when the rules leave the marks there are as they are.
 */
export function marksByRule(words: string, opening: string): [string, string] | undefined {
  const hebrew = words.match(/[א-ת]/gu)?.length ?? 0; const latin = words.match(/[A-Za-z]/gu)?.length ?? 0;
  if (!hebrew && !latin) return undefined;
  if (hebrew >= latin) return /["״“”„]/u.test(opening) ? ['"', '"'] : undefined;
  return /["״“”„'‘]/u.test(opening) ? ['“', '”'] : undefined;
}

/** A letter on both sides makes the mark an abbreviation (ד"ר, רמב"ם, תשכ"ב): it never closes a quotation. */
const inWord = (text: string, at: number): boolean => letter(text[at - 1]) && letter(text[at + 1]);
/** An in-word mark after prefix letters only, with a word after it (ב"תשורי"), may open a quotation as well. */
const afterPrefix = (text: string, at: number): boolean => inWord(text, at) && letter(text[at + 2]) && /(?:^|[^א-ת"״'׳])[והבכלמש]{1,3}$/u.test(text.slice(0, at));
const opens = (text: string, at: number): boolean => !space(text[at + 1]) && (!letter(text[at - 1]) || afterPrefix(text, at));
const closes = (text: string, at: number): boolean => !inWord(text, at) && !space(text[at - 1]) && !letter(text[at + 1]);

/** Where the quotation that starts at `at` ends, after its closing mark; quotations of the same kind inside it are stepped over. */
function end(text: string, at: number, closing: (i: number) => boolean, opening: (i: number) => boolean): number | undefined {
  let depth = 0;
  for (let i = at + 2; i < text.length; i += 1) {
    if (closing(i)) { if (!depth) return i + 1; depth -= 1; } else if (opening(i)) depth += 1;
  }
  return undefined;
}
/** The end of the quotation opened by the mark at `at`: by its proper closing mark, and only without one by another. */
function partner(text: string, at: number): number | undefined {
  const mark = text[at]!;
  const paired = PAIRS[mark];
  const straight = (i: number): boolean => STRAIGHT.includes(text[i]!);
  const nested = (i: number): boolean => straight(i) && opens(text, i);
  if (paired === undefined) return end(text, at, (i) => text[i] === mark && closes(text, i), nested) ?? end(text, at, (i) => straight(i) && closes(text, i), nested);
  const proper = end(text, at, (i) => paired.includes(text[i]!) && !inWord(text, i), (i) => text[i] === mark);
  return proper ?? (mark === '‘' ? undefined : end(text, at, (i) => straight(i) && closes(text, i), nested));
}

/**
 * The quotations of a paragraph, their marks included, in the order of the text; marks inside one are its own words.
 * `open` is the first mark with no partner: everything after it counts as quoted.
 */
export function quotationsIn(text: string): { closed: Span[]; open?: number } {
  const closed: Span[] = [];
  let open: number | undefined;
  for (let at = 0; at < text.length; at += 1) {
    const mark = text[at]!;
    if (mark === "'") {
      // an apostrophe and a geresh look the same, so only a pair that stands around words counts
      const single = /^'[^'\n]{2,}'(?=$|[\s.,;:!?)])/u.exec(text.slice(at));
      if (single && (at === 0 || /[\s(]/u.test(text[at - 1]!))) { closed.push([at, at + single[0].length]); at += single[0].length - 1; }
      continue;
    }
    const straight = STRAIGHT.includes(mark);
    if (!straight && PAIRS[mark] === undefined) continue;
    const prefixed = straight && afterPrefix(text, at);
    if (straight && inWord(text, at) && !prefixed) continue;
    const to = !straight || opens(text, at) ? partner(text, at) : undefined;
    if (to !== undefined) { closed.push([at, to]); at = to - 1; }
    // after a prefix it may just as well be an abbreviation, so alone it opens nothing
    else if (!prefixed) open ??= at;
  }
  return { closed, ...(open === undefined ? {} : { open }) };
}
