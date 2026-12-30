// What an edit did to the facts of a passage, found by code: numbers, years in Hebrew letters, quotations and citation marks.
// It does not read meaning: a dropped "not" or a number written as a word passes.
import { quotationsIn } from './quotations.ts';

export type Kind = 'numbers' | 'years' | 'quotations' | 'citations';
export type FactDiff = { changed: boolean; differences: { kind: Kind; removed: string[]; added: string[]; reordered?: true }[] };

const MARKER = /\[\^[^\]\n]+\]:?/gu;
/** A footnote definition line, a footnote marker, or a parenthetical with at most one more inside it ("(שמות ב, ג; (רש"י שם))"). */
const CITATION = /^\[\^[^\]\n]+\]:.*$|\[\^[^\]\n]+\]|\((?:[^()\n]|\([^()\n]*\))*\)/gmu;
/** Source references written outside parentheses: a Tanakh book or tractate with chapter and verse (or folio), and a folio with its side. */
const BOOKS = 'בראשית|שמות|ויקרא|במדבר|דברים|יהושע|שופטים|שמואל|מלכים|ישעיהו|ירמיהו|יחזקאל|הושע|יואל|עמוס|עובדיה|יונה|מיכה|נחום|חבקוק|צפניה|חגי|זכריה|מלאכי|תהלים|משלי|איוב|שיר השירים|רות|איכה|קהלת|אסתר|דניאל|עזרא|נחמיה|דברי הימים'
  + '|ברכות|שבת|עירובין|פסחים|שקלים|יומא|סוכה|ביצה|ראש השנה|תענית|מגילה|מועד קטן|חגיגה|יבמות|כתובות|נדרים|נזיר|סוטה|גיטין|קידושין|בבא קמא|בבא מציעא|בבא בתרא|סנהדרין|מכות|שבועות|עבודה זרה|הוריות|זבחים|מנחות|חולין|בכורות|ערכין|תמורה|כריתות|מעילה|תמיד|נדה';
const NUMERAL = `[א-ת]{1,3}(?:"[א-ת])?'?`;
const REFERENCE = new RegExp(`(?<![א-ת])[ובלמשכד]{0,2}((?:${BOOKS})\\s+${NUMERAL},\\s*${NUMERAL}(?![א-ת"])|(?<![א-ת])${NUMERAL},?\\s+ע"[אב])`, 'gu');
/** Where a sentence ends: not after "p.", "pp.", "cf." and the like, and not inside a number. */
const SENTENCE_END = /(?<!\b(?:p|pp|cf|vs|e\.g|i\.e))[.!?]+(?=["'״”’)\]]*(?:\s|$|\[\^))/gu;
/**
 * A Hebrew year or numeral with gershayim (תשפ"ד, ה'תש"ף, ט"ו, כ"ג), a folio side (ע"ב), or one letter with a geresh after a word that
 * takes a number (פרק ג'). Other abbreviations (ר', ה', תוס"פ) are left alone.
 */
const YEAR = `(?:ה')?ת{1,2}(?=[א-ת"]*")[קרש]?"?(?:ט"?[וז]|[י-צ]?"?[א-ת])`;
const NUMBERED = `ע"[אב]|ט"[וז]|[י-צ]"[א-ט]`;
const COUNTED = `(?<=(?<![\\p{L}])[ובלמשכה]{0,2}(?:עמ'|עמוד|פרק|דף|סעיף|סימן|הלכה|משנה|פסוק)\\s{1,3})[א-ת]'`;
const LETTERED = new RegExp(`(?<![\\p{L}"'])(?:${YEAR}|${NUMBERED}|${COUNTED})(?![\\p{L}"'])`, 'gu');
/** Prefix letters before such a numeral (בתשפ"ד, בט"ו) are taken off first. */
const PREFIX = new RegExp(`(?<![\\p{L}"'])[ובלמשכ]{1,2}-?(?=(?:${YEAR}|${NUMBERED})(?![\\p{L}"']))`, 'gu');

/** Typed forms of one mark are the same mark: ״ and ", ׳ and '. */
const normal = (text: string): string => text.normalize('NFC').replace(/[״“”„]/gu, '"').replace(/[׳‘’]/gu, "'");

/** Parentheticals and footnotes; a marker in the text carries the number of the sentence it follows, so moving it is a change. */
function marks(text: string): string[] {
  const prose = text.replace(/^\[\^[^\]\n]+\]:.*$/gmu, '');
  const sentence = (before: string): number => {
    const said = before.replace(MARKER, '').replace(/\((?:[^()\n]|\([^()\n]*\))*\)/gu, '').replace(/[\s"'״”’]+$/u, '');
    const ends = said.match(SENTENCE_END)?.length ?? 0;
    return /[.!?]$/u.test(said) ? ends : ends + 1;
  };
  const places = [...prose.matchAll(MARKER)].map((m) => sentence(prose.slice(0, m.index)));
  let at = 0;
  return [...text.matchAll(CITATION)].map((m) => {
    const mark = normal(m[0]);
    if (!mark.startsWith('[^') || mark.includes(']:')) return mark;
    return `${mark} (sentence ${places[at++]})`;
  });
}

/** References outside parentheses and footnote definitions (those are compared whole). */
function references(text: string): string[] {
  const bare = normal(text.replace(CITATION, ' '));
  return [...bare.matchAll(REFERENCE)].map((m) => m[1]!.replace(/["']/gu, '').replace(/\s+/gu, ' '));
}

function facts(text: string): Record<Kind, string[]> {
  const citations = [...marks(text), ...references(text)];
  const body = text.replace(MARKER, ' ');
  const quotations = body.split('\n').flatMap((line) => {
    const { closed, open } = quotationsIn(line);
    const inner = closed.map(([from, to]) => line.slice(from + 1, to - 1));
    if (open !== undefined) inner.push(line.slice(open + 1));
    return inner.map((words) => normal(words).replace(/\s+/gu, ' ').trim());
  });
  return {
    numbers: body.match(/\d+(?:[.,:]\d+)*/gu) ?? [],
    years: normal(body).replace(PREFIX, ' ').match(LETTERED) ?? [],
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
