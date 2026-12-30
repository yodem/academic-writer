import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setPathArguments } from '../src/paths.ts';
import { voiceSync, __setDataDir } from '../src/voice.ts';

// A machine that has never held the voice store (a new seat, a fresh data dir) must be able to pull it from Trove.
test('voice pull on an empty data dir writes the Trove store instead of failing on a missing profile.json', () => {
  const root = mkdtempSync(join(tmpdir(), 'aw-pull-'));
  const bin = join(root, 'bin'); mkdirSync(bin, { recursive: true });
  const remote = {
    'profile.json': JSON.stringify({ schemaVersion: 1, voiceVersion: 'remote-v' }),
    'exemplars.jsonl': '{"id":"e1","source":"p1","text":"x"}\n',
    'pairs.jsonl': '', 'style-words.json': '{"banned":[],"capped":[],"filler":[]}', 'rules.md': 'rule\n', 'CHANGELOG.jsonl': '',
  };
  // Serve the store the way the Trove CLI does for a page over 20,000 bytes: in JSON parts linked by `next`.
  const body = JSON.stringify(remote, null, 2);
  const half = Math.floor(body.length / 2);
  writeFileSync(join(root, 'part1.json'), JSON.stringify({ items: [{ pageCount: 1, pages: [{ pageNum: 1, part: 1, parts: 2, content: body.slice(0, half) }], next: { pages: '1', part: 2 } }] }));
  writeFileSync(join(root, 'part2.json'), JSON.stringify({ items: [{ pageCount: 1, pages: [{ pageNum: 1, part: 2, parts: 2, content: body.slice(half) }], next: null }] }));
  writeFileSync(join(bin, 'trove'), `#!/bin/sh\nif [ "$2" = "history" ]; then echo '{"currentVersion":1}'; exit 0; fi\nif [ "$2" = "list" ]; then echo '{"items":[{"id":"abc","title":"Voice Store — tester"}]}'; exit 0; fi\ncase "$*" in *"--part 2"*) cat ${JSON.stringify(join(root, 'part2.json'))};; *) cat ${JSON.stringify(join(root, 'part1.json'))};; esac\n`);
  chmodSync(join(bin, 'trove'), 0o755);
  const data = join(root, 'data');
  mkdirSync(join(root, 'proj/.academic-helper'), { recursive: true });
  writeFileSync(join(root, 'proj/.academic-helper/profile.md'), 'author_key: tester\n');
  __setDataDir(data);
  setPathArguments(['--data-dir', data, '--project-dir', join(root, 'proj')]);
  const savedPath = process.env.PATH;
  process.env.PATH = `${bin}:${savedPath ?? ''}`;
  try {
    assert.match(voiceSync('pull'), /voice pull: synchronized Voice Store — tester \(version 1\)/);
  } finally { process.env.PATH = savedPath; }
  const profile = JSON.parse(readFileSync(join(data, 'voice/profile.json'), 'utf8')) as { voiceVersion?: string };
  assert.equal(profile.voiceVersion, 'remote-v');
  assert.ok(existsSync(join(data, 'voice/exemplars.jsonl')));
  assert.equal(readFileSync(join(data, 'voice/rules.md'), 'utf8'), 'rule\n');
  assert.equal(readFileSync(join(data, 'voice/owner.txt'), 'utf8'), 'tester\n');
  writeFileSync(join(root, 'proj/.academic-helper/profile.md'), 'author_key: other\n');
  process.env.PATH = `${bin}:${savedPath ?? ''}`;
  try { assert.throws(() => voiceSync('push'), /belongs to tester.*nothing was pushed/); } finally { process.env.PATH = savedPath; }
});

test('voice push with no local store says to pull first instead of failing on a missing profile.json', () => {
  const root = mkdtempSync(join(tmpdir(), 'aw-push-'));
  const data = join(root, 'data');
  mkdirSync(join(root, 'proj/.academic-helper'), { recursive: true });
  writeFileSync(join(root, 'proj/.academic-helper/profile.md'), 'author_key: tester\n');
  __setDataDir(data);
  setPathArguments(['--data-dir', data, '--project-dir', join(root, 'proj')]);
  assert.throws(() => voiceSync('push'), /no local voice store to push/);
});
