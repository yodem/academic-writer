// The voice store is one author's and is shared by all projects, but a project may hold another author's article.
// `voice/owner.txt` holds the author_key of the store; the project's profile holds the author_key of its article.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const read = (path: string): string => existsSync(path) ? readFileSync(path, 'utf8') : '';
export const authorKey = (project: string): string | undefined =>
  /^author_key:[ \t]*["']?([^\s"']+)/mu.exec(read(join(project, '.academic-helper', 'profile.md')))?.[1];
export const voiceOwner = (data: string): string | undefined => read(join(data, 'voice', 'owner.txt')).trim() || undefined;
export function setVoiceOwner(data: string, key: string): void {
  mkdirSync(join(data, 'voice'), { recursive: true });
  writeFileSync(join(data, 'voice', 'owner.txt'), `${key}\n`, 'utf8');
}

/** Why the store may not be used for this project, or undefined when it may. A side without a key proves nothing, so the store stays in use. */
export function foreignVoice(project: string, data: string): string | undefined {
  const author = authorKey(project); const owner = voiceOwner(data);
  return author && owner && author !== owner ? `the saved writing style belongs to ${owner}, and this project's author is ${author}` : undefined;
}
/** A file of the store when it holds this author's style; undefined when it is missing or is another author's. */
export function ownVoiceFile(project: string, data: string, name: 'rules.md' | 'style-words.json'): string | undefined {
  const path = join(data, 'voice', name);
  return existsSync(path) && !foreignVoice(project, data) ? path : undefined;
}
