import test from 'node:test';
import assert from 'node:assert/strict';
import { factDiff } from '../src/fact-diff.ts';

const kinds = (a: string, b: string): string[] => factDiff(a, b).differences.map((d) => d.kind);

test('a change of wording only changes no fact', () => {
  assert.deepEqual(factDiff('In 1948 the text says "a b".[^p1]', 'The text, in 1948, reads “a b”.[^p1]'), { changed: false, differences: [] });
  assert.deepEqual(kinds('בתשפ״ד נדפס הספר (כהן, עמ׳ 5).', 'הספר נדפס בתשפ"ד (כהן, עמ\' 5).'), []);
});

test('numbers, years, quotations and citation marks are each reported', () => {
  assert.deepEqual(factDiff('In 1948, pp. 3-5.', 'In 1949, pp. 3–5.').differences, [{ kind: 'numbers', removed: ['1948'], added: ['1949'] }]);
  assert.deepEqual(factDiff('נדפס בתשפ"ד.', 'נדפס בתשפ"ה.').differences, [{ kind: 'years', removed: ['תשפ"ד'], added: ['תשפ"ה'] }]);
  assert.deepEqual(kinds('הוא כתב "אין כאן ספק" שם.', 'הוא כתב "יש כאן ספק" שם.'), ['quotations']);
  assert.deepEqual(kinds('Claim.[^p1]', 'Claim.'), ['citations']);
  assert.deepEqual(kinds('ראו (שמות ב, ג).', 'ראו (שמות ג, ג).'), ['citations']);
});

test('Hebrew abbreviations with gershayim are not quotations or years', () => {
  assert.deepEqual(kinds('הרמב"ם כתב בתנ״ך.', 'כתב הרמב״ם בתנ"ך.'), []);
});

test('the same numbers in another order are reported', () => {
  assert.deepEqual(factDiff('A in 1900, B in 1950.', 'A in 1950, B in 1900.').differences, [{ kind: 'numbers', removed: [], added: [], reordered: true }]);
});
