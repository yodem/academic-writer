import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setPathArguments } from '../src/paths.ts';
import { draftVoiceBook, readVoiceBook as readPages } from '../src/voice-book.ts';
import { __setDataDir, appendVoicePair, voiceBookDraft, voiceBundle, voiceFromBook, voiceMoves, voicePull, voiceUnfiled } from '../src/voice.ts';

const readVoiceBook = (text: string): ReturnType<typeof readPages> => readPages([text]);
const BOOK = `# Voice · Start here: which page for which kind of writing

> Load this page when: you write.

The page of the kind wins.

# Voice · Shared ground

> Load this page when: you write anything.

- The plain word.

## How it sounds

- Uneven sentences.

# Voice · Academic prose

> Load this page when: you write a paper.

- Open with "במאמר זה".

# Voice · Hebrew posts

> Load this page when: you write a post.

- Never announce.

# Voice · Words

> Load this page when: you check words.

One line for each word: "Never: word → better".

## In every kind of writing

- Never: יתרה מכך → בנוסף
- Never: יש לציין

## In academic prose

- At most 1 in a paragraph: לדעתי
- Leave out: כמובן

## In Hebrew posts

- Never: חידה → שאלה
- any other line

# Voice · Passages: academic prose

> Load this page when: you need samples.

Word for word.

## Paper one · opening

במאמר זה אבחן "כך".

## Paper two · claim

לדעתי, כן.

# Voice · Corrections

> Load this page when: you want to see changes.

## Hebrew posts · no announcing

- Before: אבקש לטעון שכן
- After: כן

## Academic prose · shorter

- Before: ישנה חשיבות לבחון
- After: חשוב לבחון
`;
const rows = (text: string): Array<Record<string, unknown>> => text.split('\n').filter(Boolean).map((line) => JSON.parse(line) as Record<string, unknown>);

test('the ground and the academic page become the rules; pages of other kinds stay out', () => {
  const { form, files } = readVoiceBook(BOOK);
  assert.equal(form, 'book');
  assert.match(files['rules.md'], /The plain word[\s\S]*Uneven sentences[\s\S]*Open with/);
  assert.doesNotMatch(files['rules.md'], /announce|Load this page/);
  assert.deepEqual(JSON.parse(files['style-words.json']), { banned: [{ word: 'יתרה מכך', replacement: 'בנוסף' }, { word: 'יש לציין', replacement: null }], capped: [{ word: 'לדעתי', maxPer: 'paragraph', max: 1, replacement: null }], filler: ['כמובן'] });
  assert.deepEqual(rows(files['exemplars.jsonl']).map(({ source, text }) => [source, text]), [['Paper one', 'במאמר זה אבחן "כך".'], ['Paper two', 'לדעתי, כן.']]);
  assert.deepEqual(rows(files['pairs.jsonl']).map(({ before, after }) => [before, after]), [['ישנה חשיבות לבחון', 'חשוב לבחון']]);
});

test('a new kind of writing or a page in another order changes nothing here', () => {
  const pages = BOOK.split(/^(?=# )/m);
  const moved = [pages[0], '# Voice · Talks\n\n> Load this page when: you speak.\n\n- Slow.\n\n', ...pages.slice(1).reverse()].join('');
  const drop = ({ files }: ReturnType<typeof readVoiceBook>): unknown => ({ ...files, 'profile.json': '' });
  assert.deepEqual(drop(readVoiceBook(moved)), drop(readVoiceBook(BOOK)));
});

test('a line of words that cannot be read is an error that names the line, and so is a missing ground', () => {
  assert.throws(() => readVoiceBook(BOOK.replace('- Leave out: כמובן', '- כמובן, please')), /"Voice · Words".*"- כמובן, please"; the local copy was kept/);
  assert.throws(() => readVoiceBook(BOOK.replace('- Leave out: כמובן', '-Leave out: כמובן')), /"-Leave out: כמובן"/);
  assert.throws(() => readVoiceBook(BOOK.replace('## In academic prose', '## In acadmic prose')), /no heading "In academic prose"/);
  assert.throws(() => readVoiceBook(BOOK.replace('- Open with', '# Examples\n\n- Open with')), /does not start with "Voice · ": "Examples"/);
  assert.throws(() => readVoiceBook(BOOK.replace('# Voice · Shared ground', '# Voice · The ground')), /no page "Voice · Shared ground"/);
  for (const title of ['Academic prose', 'Words', 'Passages: academic prose', 'Corrections']) assert.throws(() => readVoiceBook(BOOK.replace(`# Voice · ${title}\n`, `# Voice · Old ${title}\n`)), new RegExp(`no page "Voice · ${title}"`));
  assert.throws(() => readVoiceBook(BOOK.replace('- After: חשוב לבחון', '- Afterwards: חשוב לבחון')), /"Academic prose · shorter".*no line "- After: "/);
  assert.throws(() => readVoiceBook('# Something else\n\ntext'), /cannot read; the local copy was kept/);
});

test('the older forms are read: one JSON page, and numbered pages of JSON', () => {
  const old = { 'profile.json': '{"schemaVersion":1}', 'rules.md': 'one "rule"\n' };
  const json = JSON.stringify(old);
  const numbered = (parts: string[]): string => parts.map((part, i) => `# Voice store ${i + 1}/${parts.length}\n\n${JSON.stringify(part)}\n`).join('\n');
  assert.deepEqual(readVoiceBook(json), { form: 'json', files: old });
  assert.deepEqual(readVoiceBook(numbered([json.slice(0, 20), json.slice(20)])), { form: 'json', files: old });
  assert.throws(() => readVoiceBook(numbered([json]).replace('1/1', '1/2')), /missing a page/);
  assert.deepEqual(readPages([json.slice(0, 31), json.slice(31)]).files, old); // cut inside a string
});

test('the draft of a voice book holds everything of the local store and is read back', () => {
  const store = {
    'profile.json': '{"schemaVersion":1}', 'rules.md': '1. rule\n\n# a heading\n',
    'exemplars.jsonl': '{"id":"e1","source":"Paper","text":"first\\n\\n## inner"}\n',
    'pairs.jsonl': '{"before":"a b","after":"c"}\n{"before":"gone","after":""}\n',
    'style-words.json': '{"banned":[{"word":"x","replacement":"y"}],"capped":[{"word":"z","maxPer":"chapter","max":2}],"filler":["w"]}',
  };
  const { files } = readVoiceBook(draftVoiceBook(store));
  assert.match(files['rules.md'], /1\. rule\n\n\\# a heading/);
  assert.match(String(rows(files['exemplars.jsonl'])[0]?.text), /first\n\n\\## inner/);
  assert.deepEqual(rows(files['pairs.jsonl']).map(({ before, after }) => [before, after]), [['a b', 'c'], ['gone', '']]);
  assert.deepEqual(JSON.parse(files['style-words.json']), { banned: [{ word: 'x', replacement: 'y' }], capped: [{ word: 'z', maxPer: 'chapter', max: 2, replacement: null }], filler: ['w'] });
});

// ---------------------------------------------------------------- the pull, against a fake Trove that refuses every write

type Remote = { version: number | null; body: string; reads: number };
function world(t: { after: (fn: () => void) => void }, body: string) {
  const root = mkdtempSync(join(tmpdir(), 'aw-voice-')); const state = join(root, 'remote.json'); const data = join(root, 'data'); const dir = join(data, 'voice');
  const read = (): Remote => JSON.parse(readFileSync(state, 'utf8')) as Remote;
  const set = (patch: Partial<Remote>): void => writeFileSync(state, JSON.stringify({ ...read(), ...patch }));
  writeFileSync(state, JSON.stringify({ version: 1, body, reads: 0 }));
  mkdirSync(join(root, 'bin')); mkdirSync(dir, { recursive: true }); mkdirSync(join(root, 'proj/.academic-helper'), { recursive: true });
  writeFileSync(join(root, 'proj/.academic-helper/profile.md'), 'author_key: tester\n');
  writeFileSync(join(root, 'bin/trove'), `#!/usr/bin/env node
const fs = require('fs'); const file = ${JSON.stringify(state)}; const r = JSON.parse(fs.readFileSync(file, 'utf8')); const cmd = process.argv[3];
if (cmd === 'list') console.log(JSON.stringify({ items: [{ id: 'abc', title: 'Voice Store — tester' }] }));
else if (cmd === 'history') console.log(JSON.stringify(r.version === null ? {} : { currentVersion: r.version }));
else if (cmd === 'read') { r.reads++; fs.writeFileSync(file, JSON.stringify(r)); console.log(JSON.stringify({ items: [{ pageCount: 1, pages: [{ pageNum: 1, content: r.body }], next: null }] })); }
else { console.error('a write'); process.exit(9); }
`);
  chmodSync(join(root, 'bin/trove'), 0o755);
  const saved = process.env.PATH; process.env.PATH = `${join(root, 'bin')}:${saved ?? ''}`;
  t.after(() => { process.env.PATH = saved; rmSync(root, { recursive: true, force: true }); });
  __setDataDir(data); setPathArguments(['--data-dir', data, '--project-dir', join(root, 'proj')]);
  return { data, dir, read, set, file: (name: string): string => readFileSync(join(dir, name), 'utf8') };
}

test('a pull brings the book, a second one reads nothing, and a change of the book arrives', async (t) => {
  const w = world(t, BOOK);
  assert.match(voicePull(), /Voice Store — tester, version 1$/);
  assert.ok(voiceFromBook());
  assert.equal((await voiceBundle({ n: 6, pairs: 2, runId: 'r' })).exemplars.length, 2);
  assert.match(voicePull(), /already up to date/);
  assert.equal(w.read().reads, 1);
  w.set({ version: 2, body: BOOK.replace('The plain word', 'The short word') });
  voicePull();
  assert.match(w.file('rules.md'), /The short word/);
  assert.ok(!existsSync(join(w.dir, 'backups')));
});

test('a correction from this computer stays in use until the book holds it', (t) => {
  const w = world(t, BOOK);
  voicePull();
  appendVoicePair({ before: 'ניתן לומר כי הוא צודק', after: 'הוא צודק', source: 'run' }, w.data);
  w.set({ version: 2, body: BOOK.replace('לדעתי, כן.', 'לדעתי, הוא צודק.') }); // the same words in a passage do not file the correction
  assert.match(voicePull(), /1 correction\(s\) from this computer are not in the voice book yet/);
  assert.equal(rows(w.file('pairs.jsonl')).length, 2);
  assert.match(voiceUnfiled(), /- Before: ניתן לומר כי הוא צודק\n- After: הוא צודק/);
  w.set({ version: 3, body: `${BOOK}\n## Hebrew posts · plain\n\n- Before: ניתן לומר כי הוא צודק\n- After: הוא צודק\n` });
  assert.match(voicePull(), /1 correction/); // filed for posts only: it still has to shape academic drafts from here
  w.set({ version: 4, body: `${BOOK}\n## Academic prose · plain\n\n- Before: ניתן לומר כי הוא צודק\n- After: הוא צודק\n` });
  assert.doesNotMatch(voicePull(), /not in the voice book/);
  assert.equal(rows(w.file('pairs.jsonl')).length, 2);
  assert.equal(voiceUnfiled(), '');
});

test('what cannot be read leaves the last good copy, whatever the reason', (t) => {
  const w = world(t, BOOK);
  voicePull(); const good = w.file('rules.md');
  for (const patch of [{ version: 2, body: BOOK.replace('- Leave out:', '- Drop') }, { version: 3, body: '' }, { version: null }] as const) {
    w.set(patch); assert.throws(() => voicePull(), /the local copy was kept/); assert.equal(w.file('rules.md'), good);
  }
});

test('local edits are replaced by the book, and a copy of them is kept', (t) => {
  const w = world(t, BOOK);
  writeFileSync(join(w.dir, 'rules.md'), 'mine\n');
  assert.match(voicePull(), /the copy that was here is in .*backups/);
  const [backup] = readdirSync(join(w.dir, 'backups'));
  assert.equal(w.file(`backups/${backup}/rules.md`), 'mine\n');
});

test('an old JSON store does not replace a newer local one, and the local one can become a book', (t) => {
  const w = world(t, JSON.stringify({ 'profile.json': '{"schemaVersion":1}', 'rules.md': 'old\n' }));
  voicePull();
  assert.equal(w.file('rules.md'), 'old\n'); assert.ok(!voiceFromBook());
  writeFileSync(join(w.dir, 'rules.md'), 'newer\n'); w.set({ version: 2 });
  assert.match(voicePull(), /was kept — turn it into a voice book/);
  assert.equal(w.file('rules.md'), 'newer\n');
  assert.match(readFileSync(voiceBookDraft(), 'utf8'), /# Voice · Academic prose\n[\s\S]*newer/);
});

test('with a voice book, rules are not derived on this computer', async (t) => {
  world(t, BOOK); voicePull();
  await assert.rejects(voiceMoves('r'), /trove:book-writer/);
});

test('a failure while the new files are written leaves the whole local store', (t) => {
  const w = world(t, BOOK);
  voicePull(); const before = ['profile.json', 'exemplars.jsonl', 'style-words.json', 'rules.md'].map(w.file);
  mkdirSync(join(w.dir, '.style-words.json.pull')); w.set({ version: 2, body: BOOK.replace('The plain word', 'The short word') });
  assert.throws(() => voicePull());
  assert.deepEqual(['profile.json', 'exemplars.jsonl', 'style-words.json', 'rules.md'].map(w.file), before);
  rmSync(join(w.dir, '.style-words.json.pull'), { recursive: true });
  voicePull();
  assert.match(w.file('rules.md'), /The short word/);
});
